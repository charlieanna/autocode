"""Linked worktree .git-file inventory checks across planning, plan review, replay and recovery (#4627)."""

import json
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

import autocode as runner
import autocode_check_replay as check_replay
import autocode_completion_result as completion_result
import autocode_goal_lifecycle as lifecycle
import autocode_goals as goals
import autocode_plan_defects as plan_defects
import autocode_planning as planning
import autocode_planning_artifacts as artifacts
import autocode_report_check as report_check
import autocode_resolver_human as human
import autocode_support as support
import autocode_validate_task_steps as task_steps
import autocode_verification_plan as plan
import autocode_verify as verify
import autocode_worktree_inventory as worktree_inventory
import autopilot
from goal_fixtures import body

from tests import test_subprocess as cli_tests

EXPECTED_DELIVERABLES = [
    "architecture/components.json",
    "architecture/contracts/click_event.schema.json",
    "architecture/dependency_trace.json",
    "architecture/smoke.json",
]

INLINE_INVENTORY = shlex.join(
    [
        sys.executable,
        "-c",
        "from pathlib import Path; assert {p.name for p in Path('.').iterdir() if p.name != '.git'} == {'architecture'}",
    ]
)


# The exact architecture-two-services bug: os.walk filters `.git` only from dirs, never from files.
UNSAFE_OS_WALK_CODE = (
    "import os; files = [];\n"
    "for root, dirs, fnames in os.walk('.'):\n"
    "    dirs[:] = [d for d in dirs if d not in ('.git', '.autocode')]\n"
    "    for f in fnames:\n"
    "        files.append(os.path.relpath(os.path.join(root, f), '.'))\n"
    f"assert sorted(files) == {EXPECTED_DELIVERABLES!r}, sorted(files)\n"
)
UNSAFE_OS_WALK_CMD = shlex.join([sys.executable, "-c", UNSAFE_OS_WALK_CODE])

PORTABLE_OS_WALK_CODE = (
    "import os; files = [];\n"
    "for root, dirs, fnames in os.walk('.'):\n"
    "    dirs[:] = [d for d in dirs if d not in ('.git', '.autocode')]\n"
    "    for f in fnames:\n"
    "        if f == '.git':\n"
    "            continue\n"
    "        files.append(os.path.relpath(os.path.join(root, f), '.'))\n"
    f"assert sorted(files) == {EXPECTED_DELIVERABLES!r}, sorted(files)\n"
)
PORTABLE_OS_WALK_CMD = shlex.join([sys.executable, "-c", PORTABLE_OS_WALK_CODE])

# A slipped-past inventory check: avoids literal os.walk/iterdir/find AST patterns by loading a
# dynamic directory reader via importlib, so it tests runtime deterministic observation when a
# worktree-unsafe check was already approved.
SLIPPED_PAST_CODE = (
    "import importlib, os; mod = importlib.import_module('os'); walk = getattr(mod, 'walk'); files = [];\n"
    "for r, d, fs in walk('.'):\n"
    "    d[:] = [x for x in d if x not in ('.git', '.autocode')]\n"
    "    files.extend(os.path.relpath(os.path.join(r, f), '.') for f in fs)\n"
    f"assert sorted(files) == {EXPECTED_DELIVERABLES!r}, sorted(files)\n"
)
SLIPPED_PAST_CMD = shlex.join([sys.executable, "-c", SLIPPED_PAST_CODE])


def seed_design_deliverables(root: Path) -> None:
    arch = root / "architecture"
    (arch / "contracts").mkdir(parents=True, exist_ok=True)
    (arch / "components.json").write_text(json.dumps([{"id": "link-service"}, {"id": "analytics-service"}]) + "\n")
    (arch / "dependency_trace.json").write_text(json.dumps({"edges": [["analytics-service", "link-service"]]}) + "\n")
    (arch / "contracts" / "click_event.schema.json").write_text(
        json.dumps({"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]}) + "\n"
    )
    (arch / "smoke.json").write_text(json.dumps({"version": 1, "steps": []}) + "\n")


def run_git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", *args],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def init_empty_repo(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    run_git(root, "commit", "--allow-empty", "-qm", "init")


def design_contract(method: str, step: str | None = None) -> dict:
    value = body()
    value["task_kind"] = "build"
    value["deliverables"] = list(EXPECTED_DELIVERABLES)
    value["acceptance_criteria"] = [
        {
            "id": "C1",
            "criterion": "Deliver only the four architecture design files and no application code.",
            "verification_method": method,
            "human_review": False,
        }
    ]
    value["milestones"] = [
        {
            "id": "M1",
            "objective": "Write the four architecture JSON files.",
            "affected_paths": list(EXPECTED_DELIVERABLES),
            "acceptance_criteria": ["C1"],
            "depends_on": [],
        }
    ]
    value["initial_task"] = {
        "objective": "Write the four architecture JSON files.",
        "affected_paths": list(EXPECTED_DELIVERABLES),
        "kind": "implement",
        "milestone_id": "M1",
        "requirements": ["Deliver only the four design files."],
        "acceptance_criteria": ["C1"],
        "validation_plan": [step if step is not None else method],
    }
    return value


class RegularVsLinkedWorktreeInventoryTests(unittest.TestCase):
    """Same os.walk inventory in a regular checkout vs a linked worktree, with real failure controls."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "regular"
        init_empty_repo(self.repo)
        seed_design_deliverables(self.repo)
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
                "deliverables",
            ],
            check=True,
        )
        self.worktree = self.root / "linked"
        subprocess.run(
            ["git", "-C", str(self.repo), "worktree", "add", "-q", "--detach", str(self.worktree)], check=True
        )
        self.addCleanup(
            subprocess.run,
            ["git", "-C", str(self.repo), "worktree", "remove", "--force", str(self.worktree)],
            check=False,
        )

    def run_cmd(self, cwd: Path, cmd: str):
        return subprocess.run(["/bin/sh", "-c", cmd], cwd=cwd, capture_output=True, text=True)

    def test_unsafe_os_walk_passes_regular_checkout_but_counts_dot_git_file_in_linked_worktree(self):
        self.assertTrue((self.repo / ".git").is_dir())
        self.assertTrue((self.worktree / ".git").is_file())
        regular = self.run_cmd(self.repo, UNSAFE_OS_WALK_CMD)
        linked = self.run_cmd(self.worktree, UNSAFE_OS_WALK_CMD)
        self.assertEqual(0, regular.returncode, regular.stderr)
        self.assertNotEqual(0, linked.returncode)
        self.assertIn(".git", linked.stderr)

    def test_inline_inventory_filters_match_assigned_filters_and_still_find_extra_files(self):
        for command in (
            INLINE_INVENTORY,
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "import os; assert sorted(n for n in os.listdir() if n != '.git') == ['architecture']",
                ]
            ),
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "import os; items = [n for n in os.listdir() if n != '.git']; assert items == ['architecture']",
                ]
            ),
        ):
            with self.subTest(command=command):
                for cwd in (self.repo, self.worktree):
                    self.assertEqual(0, self.run_cmd(cwd, command).returncode)
                    extra = cwd / ".gitignore"
                    extra.write_text("*.pyc\n")
                    try:
                        self.assertNotEqual(0, self.run_cmd(cwd, command).returncode)
                    finally:
                        extra.unlink()
                plan.refuse_new_plan([("AC1", f"Run `{command}` and confirm exit 0.")])

    def test_changing_directory_and_naming_it_directly_check_the_same_files(self):
        for script in (
            "cd architecture && find . -type f",
            "cd ./architecture/contracts && find . -type f",
            "cd architecture && sh -c 'find . -type f'",
            "find architecture -type f",
        ):
            count = 1 if "contracts" in script else 4
            command = shlex.join(["sh", "-c", f"{script} | wc -l | grep -q '{count}$'"])
            with self.subTest(command=command):
                for cwd in (self.repo, self.worktree):
                    self.assertEqual(0, self.run_cmd(cwd, command).returncode)
                    extra = cwd / "architecture/contracts/extra"
                    extra.touch()
                    try:
                        self.assertNotEqual(0, self.run_cmd(cwd, command).returncode)
                    finally:
                        extra.unlink()
                plan.refuse_new_plan([("AC1", f"Run `{command}` and confirm exit 0.")])

    def test_portable_inventory_counts_identically_in_both_and_still_catches_real_defects(self):
        for cwd in (self.repo, self.worktree):
            with self.subTest(checkout=cwd.name):
                ok = self.run_cmd(cwd, PORTABLE_OS_WALK_CMD)
                self.assertEqual(0, ok.returncode, ok.stderr)

                # Genuine fifth file must still fail.
                extra = cwd / "extra.py"
                extra.write_text("print('app code')\n")
                try:
                    failed_extra = self.run_cmd(cwd, PORTABLE_OS_WALK_CMD)
                    self.assertNotEqual(0, failed_extra.returncode)
                    self.assertIn("extra.py", failed_extra.stderr)
                finally:
                    extra.unlink()

                # Unexpected/changed .gitignore must NOT be hidden.
                gitignore = cwd / ".gitignore"
                gitignore.write_text("*.pyc\n")
                try:
                    failed_ignore = self.run_cmd(cwd, PORTABLE_OS_WALK_CMD)
                    self.assertNotEqual(0, failed_ignore.returncode)
                    self.assertIn(".gitignore", failed_ignore.stderr)
                finally:
                    gitignore.unlink()

                # Missing schema must still fail.
                schema = cwd / "architecture/contracts/click_event.schema.json"
                saved = schema.read_text()
                schema.unlink()
                try:
                    failed_schema = self.run_cmd(cwd, PORTABLE_OS_WALK_CMD)
                    self.assertNotEqual(0, failed_schema.returncode)
                finally:
                    schema.write_text(saved)


class PlanningAndPlanReviewTests(unittest.TestCase):
    """Detect worktree-unsafe inventory checks BEFORE plan approval across planning, plan review and tasks."""

    def test_assertion_message_or_unrelated_filter_cannot_exclude_an_unfiltered_root_listing(self):
        for code in (
            "assert os.listdir() == ['a'], [x for x in os.listdir() if x != '.git']",
            "assert os.listdir() == [x for x in expected if x != '.git']",
            "assert [x for x in os.listdir() if other != '.git'] == ['a']",
            "assert [x for x in os.listdir() if not x.startswith('.git')] == ['a']",
            "assert [x for x in os.listdir() if not x.startswith('.')] == ['a']",
            "assert [x for x in os.listdir() if x != '.git' and not x.startswith('.git')] == ['a']",
            "assert [x for x in os.listdir() if x and other != '.git'] == ['a']",
            "items = [x for x in os.listdir() if not x.startswith('.')]; assert items == ['a']",
            "items = [x for x in os.listdir() if x != '.git' and not x.startswith('.git')]; assert items == ['a']",
        ):
            with self.subTest(code=code):
                command = shlex.join([sys.executable, "-c", "import os; " + code])
                with self.assertRaisesRegex(ValueError, r"\.git"):
                    plan.refuse_new_plan([("AC1", f"Run `{command}` and confirm exit 0.")])

    def test_filter_must_compare_text_with_a_filename_not_a_path_or_directory_entry(self):
        for source in ("Path().iterdir()", "os.scandir()", "entries()"):
            for style in ("assert {expr} == ['a']", "items = {expr}; assert items == ['a']"):
                for operand in ("x", "x.name"):
                    with self.subTest(source=source, style=style, operand=operand):
                        expr = f"[x.name for x in {source} if {operand} != '.git']"
                        code = "from pathlib import Path; import os; from os import scandir as entries; "
                        command = shlex.join([sys.executable, "-c", code + style.format(expr=expr)])
                        self.assertEqual(operand == "x", bool(plan.worktree_git_file_problem(command)))

    def test_subdirectory_listing_is_checked_without_running_any_planned_code(self):
        with tempfile.TemporaryDirectory() as root:
            marker = Path(root) / "premature"
            command = f"touch {shlex.quote(str(marker))} && cd package && " + shlex.join(
                [sys.executable, "-c", "import os; assert os.listdir('.')"]
            )
            plan.refuse_new_plan([("AC1", f"Run `{command}` and confirm exit 0.")])
            self.assertFalse(marker.exists())

    def test_nested_check_must_still_exclude_git_when_it_walks_the_root(self):
        for script in (
            "cd . && find . -type f",
            "cd nested && cd .. && find . -type f",
            "cd nested && find .. -type f",
            "cd .. && find . -type f",
            "cd nested && python3 -c \"import os; assert os.listdir('..')\"",
            "cd nested && python3 -c \"from pathlib import Path; assert list(Path('..').iterdir())\"",
            "cd nested && find . .. -type f",
            "cd $DIR && find . -type f",
            "cd missing || find . -type f",
            "cd nested | find . -type f",
            "echo ok | cd nested && find . -type f",
        ):
            with self.subTest(script=script):
                command = shlex.join(["sh", "-c", script])
                with self.assertRaisesRegex(ValueError, r"\.git"):
                    plan.refuse_new_plan([("AC1", f"Run `{command}` and confirm exit 0.")])

    def test_refuse_new_plan_rejects_worktree_unsafe_inventories_and_accepts_portable_ones(self):
        unsafe_commands = [
            UNSAFE_OS_WALK_CMD,
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "import os; files=[]\n"
                    "for r,d,fs in os.walk('.'):\n"
                    "    if '.git' in d: d.remove('.git')\n"
                    "    files.extend(fs)\n"
                    "assert len(files) == 4",
                ]
            ),
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "from pathlib import Path; "
                    "found = {p.name for p in Path('.').iterdir() if p.is_file()}; "
                    "assert found == {'README.md'}",
                ]
            ),
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "from pathlib import Path; "
                    "found = [str(p) for p in Path('.').rglob('*') if p.is_file() and not str(p).startswith('.git/')]; "
                    "assert found == ['architecture/components.json']",
                ]
            ),
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "import os; found = [f for f in os.listdir('.') if os.path.isfile(f)]; assert found == ['a.txt']",
                ]
            ),
            "find . -type f ! -path './.git/*' ! -path './.autocode/*'",
            # Defect 2 false negatives: negated is_dir, positive is_dir, root=='.' ternary,
            # '.git' in root, indirect dirs filtering, negative extension/prefix/suffix filters,
            # startswith('.git'), and find prune restricted by -type d or grouped non-git prune.
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "from pathlib import Path; "
                    "found = [p.name for p in Path('.').iterdir() if not p.is_dir()]; "
                    "assert found == ['README.md']",
                ]
            ),
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "import os; found = [e.name for e in os.scandir('.') if not e.is_dir()]; assert found == ['a.txt']",
                ]
            ),
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "from pathlib import Path; "
                    "found = [str(p) for p in Path('.').rglob('*') if not p.is_dir() and '.git/' not in str(p)]; "
                    "assert found == ['architecture/components.json']",
                ]
            ),
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "from pathlib import Path; "
                    "found = [p.name for p in Path('.').iterdir() if p.is_dir()]; "
                    "assert found == ['architecture']",
                ]
            ),
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "import os; files = []\n"
                    "for root, dirs, fnames in os.walk('.'):\n"
                    "    dirs[:] = [d for d in dirs if d != '.git']\n"
                    "    for f in fnames:\n"
                    "        rel = f if root == '.' else os.path.join(root, f)\n"
                    "        files.append(rel)\n"
                    "assert files",
                ]
            ),
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "import os; files = []\n"
                    "for root, dirs, fnames in os.walk('.'):\n"
                    "    if '.git' in root:\n"
                    "        continue\n"
                    "    files.extend(fnames)\n"
                    "assert files",
                ]
            ),
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "import os; files = []\n"
                    "for root, dirs, fnames in os.walk('.'):\n"
                    "    keep = [x for x in dirs if x != '.git']\n"
                    "    dirs[:] = keep\n"
                    "    files.extend(fnames)\n"
                    "assert files",
                ]
            ),
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "import os; files = []\n"
                    "for root, dirs, fnames in os.walk('.'):\n"
                    "    dirs[:] = [d for d in dirs if d != '.git']\n"
                    "    for f in fnames:\n"
                    "        if f.endswith('.pyc'):\n"
                    "            continue\n"
                    "        files.append(f)\n"
                    "assert files",
                ]
            ),
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "import os; files = []\n"
                    "for root, dirs, fnames in os.walk('.'):\n"
                    "    dirs[:] = [d for d in dirs if d != '.git']\n"
                    "    for f in fnames:\n"
                    "        if not f.endswith('.pyc'):\n"
                    "            files.append(f)\n"
                    "assert files",
                ]
            ),
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "import os; files = []\n"
                    "for root, dirs, fnames in os.walk('.'):\n"
                    "    dirs[:] = [d for d in dirs if d != '.git']\n"
                    "    for f in fnames:\n"
                    "        if not f.startswith('test_'):\n"
                    "            files.append(f)\n"
                    "assert files",
                ]
            ),
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "from pathlib import Path; "
                    "found = [p.as_posix() for p in Path('.').rglob('*') if p.is_file() and p.suffix != '.pyc']; "
                    "assert found",
                ]
            ),
            "find . -type d -name .git -prune -o -type f -print",
            "find . \\( -type d -name .git \\) -prune -o -type f -print",
            "find . \\( -path './.git/*' -o -name '.autocode' \\) -prune -o -type f -print",
        ]
        for cmd in unsafe_commands:
            with self.subTest(unsafe=cmd):
                with self.assertRaises(ValueError) as refused:
                    plan.refuse_new_plan([("AC1's verification_method", f"Run `{cmd}` and confirm exit 0.")])
                self.assertIn(".git", str(refused.exception))
                self.assertIn(plan.WORKTREE_GIT_METADATA_RULE, str(refused.exception))

        startswith_git_cmd = shlex.join(
            [
                sys.executable,
                "-c",
                "import os; files = []\n"
                "for root, dirs, fnames in os.walk('.'):\n"
                "    dirs[:] = [d for d in dirs if d != '.git']\n"
                "    for f in fnames:\n"
                "        if f.startswith('.git'):\n"
                "            continue\n"
                "        files.append(f)\n"
                "assert files",
            ]
        )
        with self.assertRaises(ValueError) as startswith_refused:
            plan.refuse_new_plan([("AC1's verification_method", f"Run `{startswith_git_cmd}` and confirm exit 0.")])
        self.assertIn(".gitignore", str(startswith_refused.exception))

        safe_commands = [
            PORTABLE_OS_WALK_CMD,
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "import os; files = []; skipped = 0\n"
                    "for root, dirs, fnames in os.walk('.'):\n"
                    "    dirs[:] = [d for d in dirs if d not in ('.git', '.autocode')]\n"
                    "    for f in fnames:\n"
                    "        if f == '.git':\n"
                    "            skipped += 1\n"
                    "            continue\n"
                    "        files.append(f)\n"
                    "assert files",
                ]
            ),
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "from pathlib import Path; "
                    "found = [p.as_posix() for p in Path('.').rglob('*') if p.is_file() and '.git' not in p.parts]; "
                    "assert found == ['architecture/components.json']",
                ]
            ),
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "from pathlib import Path; "
                    "found = {p.name for p in Path('.').iterdir() if p.is_file() and p.name != '.git'}; "
                    "assert found == {'README.md'}",
                ]
            ),
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "import os; files = [f for _, _, fs in os.walk('architecture') for f in fs]; assert files",
                ]
            ),
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "import os; files = [f for _, d, fs in os.walk('.') for f in fs if f.endswith('.json')]; assert files",
                ]
            ),
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "import os; files = []\n"
                    "for root, dirs, fnames in os.walk('.'):\n"
                    "    if root == '.':\n"
                    "        continue\n"
                    "    files.extend(fnames)\n"
                    "assert files",
                ]
            ),
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "import os; files = []\n"
                    "for root, dirs, fnames in os.walk('.'):\n"
                    "    for f in fnames:\n"
                    "        if not f.endswith('.json'):\n"
                    "            continue\n"
                    "        files.append(f)\n"
                    "assert files",
                ]
            ),
            shlex.join(
                [
                    sys.executable,
                    "-c",
                    "from pathlib import Path; "
                    "found = [p.as_posix() for p in Path('.').rglob('*') if p.is_file() and p.suffix == '.json']; "
                    "assert found",
                ]
            ),
            "find . -name .git -prune -o -name .autocode -prune -o -type f -print",
            "find . \\( -name .git \\) -prune -o -type f -print",
            "find . \\( -name .git -o -type d -name .autocode \\) -prune -o -type f -print",
            "find . -type f -regex '.*\\.json$'",
            "find . -type f -name '*.json'",
            "git ls-files",
        ]
        for cmd in safe_commands:
            with self.subTest(safe=cmd):
                plan.refuse_new_plan([("AC1's verification_method", f"Run `{cmd}` and confirm exit 0.")])

    def test_install_draft_and_report_check_refuse_unsafe_os_walk_before_approval(self):
        unsafe_method = f"Run `{UNSAFE_OS_WALK_CMD}` and confirm it exits 0."
        portable_method = f"Run `{PORTABLE_OS_WALK_CMD}` and confirm it exits 0."
        state = {"task_id": "t", "answers": {}, "user_events": []}
        with self.assertRaises(ValueError) as refused:
            lifecycle.install_draft(state, design_contract(unsafe_method), origin="plan")
        self.assertIn(".git", str(refused.exception))
        self.assertNotIn("goal_contract", state)

        spec = report_check.build_spec(stage="draft_plan", workspace=".", schema={})
        errors = report_check.check_report(json.dumps({"contract": design_contract(unsafe_method)}), spec=spec)
        self.assertTrue(any(".git" in err and "worktree" in err.lower() for err in errors), errors)

        lifecycle.install_draft(state, design_contract(portable_method), origin="plan")
        self.assertEqual(1, state["goal_contract"]["revision"])

    def test_plan_review_adaptive_approval_refuses_preexisting_unsafe_draft_and_routes_to_revise_plan(self):
        from units import autoplanner

        unsafe_method = f"Run `{UNSAFE_OS_WALK_CMD}` and confirm it exits 0."
        state = {
            "task_id": "t-review",
            "task": "Design two services",
            "answers": {},
            "user_events": [],
            "settings": {"joint_planning": True, "adaptive_planning": True},
            "planning": {"plan_review_calls": 1, "reports": {}, "final_token": None},
        }
        with patch.object(plan, "refuse_new_plan"):
            lifecycle.install_draft(state, design_contract(unsafe_method), origin="planner_draft", queue_human=False)
        review_value = {"summary": "Looks good", "concerns": []}
        autoplanner.after_challenge(state, review_value, {"output": "review_plan-01.json", "stage": "review_plan"})
        self.assertEqual("revise_plan", state["next_stage"])
        self.assertIn(".git", state["planning"]["adaptive"].get("approval_refused", ""))
        self.assertNotEqual("AWAITING_GOAL_APPROVAL", state.get("status"))

    def test_plan_review_refuses_concern_acceptance_test_prescribing_unsafe_os_walk(self):
        root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, root, True)
        state = {
            "task_id": "t-pr",
            "task": "Design two services",
            "workspace": str(root),
            "answers": {},
            "user_events": [],
            "acceptance_criteria": [],
            "settings": {
                "joint_planning": True,
                "planning_flow": "v2",
                "roles": {
                    "requirements": {"engine": "opencode", "model": "zai-coding-plan/glm-5.3"},
                    "planner": {"engine": "opencode", "model": "zai-coding-plan/glm-5.3"},
                    "plan_reviewer": {
                        "engine": "opencode",
                        "model": planning.PINNED_REVIEWER_MODEL,
                        "model_pinned": True,
                    },
                },
            },
        }
        reqs = design_contract(f"Run `{PORTABLE_OS_WALK_CMD}`.")
        for field in (*goals.BRIEF_FIELDS, "initial_task"):
            reqs.pop(field, None)
        autopilot.apply_planning(
            state, "requirements", {"requirements": reqs, "summary": "ok"}, {"output": "req.json"}, run_dir=root
        )
        artifacts.flush_pending(state, root)
        autopilot.apply_planning(
            state,
            "plan",
            {"contract": design_contract(f"Run `{PORTABLE_OS_WALK_CMD}`."), "summary": "plan"},
            {"output": "plan.json"},
            run_dir=root,
        )
        artifacts.flush_pending(state, root)
        bad_concern = {
            "summary": "Add inventory check",
            "concerns": [
                {
                    "id": "CON-1",
                    "blocking": True,
                    "concern": "Check file inventory",
                    "requested_change": "Check files",
                    "acceptance_test": f"Run `{UNSAFE_OS_WALK_CMD}` and confirm it exits 0.",
                    "evidence_refs": [],
                }
            ],
        }
        with self.assertRaises(ValueError) as refused:
            autopilot.apply_planning(state, "plan_review", bad_concern, {"output": "review.json"}, run_dir=root)
        self.assertIn(".git", str(refused.exception))

    def test_task_steps_and_prompts_carry_the_worktree_git_rule(self):
        from units import autoplanner, autoresolver, autoreview
        from units.common import ModelRequest

        state = {"goal_contract": {"body": design_contract(f"Run `{PORTABLE_OS_WALK_CMD}`.")}}
        task = {"kind": "implement", "validation_plan": [UNSAFE_OS_WALK_CMD], "requirements": []}
        with self.assertRaises(ValueError) as refused:
            task_steps.refuse(state, task, {}, ".", ".", object(), continuation=True)
        self.assertIn(plan.WORKTREE_GIT_METADATA_RULE, str(refused.exception))

        plan_state = {
            "version": 3,
            "task_id": "t-prompts",
            "task": "Design two services",
            "workspace": ".",
            "settings": {
                "joint_planning": True,
                "roles": {
                    "requirements": {"engine": "codex"},
                    "task_planner": {"engine": "codex"},
                    "plan_reviewer": {"engine": "codex"},
                },
            },
            "answers": {},
            "user_events": [],
        }
        for stage in ("draft_plan", "review_plan"):
            prompt = autoplanner.prepare(plan_state, stage, "/run/state.json", runner.SCHEMA_DIR).prompt
            self.assertIn(plan.WORKTREE_GIT_METADATA_RULE, prompt)
        for stage in ("requirements_gather", "requirements"):
            req_state = (
                {**plan_state, "settings": {**plan_state["settings"], "planning_flow": "v2"}}
                if stage == "requirements"
                else plan_state
            )
            prompt = autoplanner.prepare(req_state, stage, "/run/state.json", runner.SCHEMA_DIR).prompt
            self.assertNotIn(plan.WORKTREE_GIT_METADATA_RULE, prompt)
        upstream = ModelRequest(
            "task_planner",
            "review_completion",
            "Review it.\nCURRENT HANDOFF DATA\n{}",
            {},
            goals.role_schema(support.read(runner.SCHEMA_DIR / "v2/astra-decision.schema.json"), "task_planner"),
            False,
        )
        with patch.object(autoreview, "execution_request", return_value=upstream):
            for stage in ("review_completion", "review_checkpoint"):
                req = autoreview.prepare({"settings": {}}, stage, "/run/state.json", None)
                self.assertIn(plan.WORKTREE_GIT_METADATA_RULE, req.prompt.split("CURRENT HANDOFF DATA\n", 1)[0])
        res_state = {
            "workspace": "/ws",
            "settings": {"roles": {"task_planner": {"engine": "codex"}}},
            "resolution_request": {"source_revision": "r"},
        }
        with (
            patch.object(autoresolver, "guard"),
            patch.object(autoresolver, "execution_request", return_value=upstream),
        ):
            req = autoresolver.prepare(res_state, "resolve", "/run/state.json", None)
        self.assertIn(plan.WORKTREE_GIT_METADATA_RULE, req.prompt.split("CURRENT HANDOFF DATA\n", 1)[0])


class ApprovedPlanRecoveryTests(unittest.TestCase):
    """Deterministic classification, candidate preservation and bounded recovery for already-approved plans."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.workspace = self.root / "project"
        init_empty_repo(self.workspace)
        seed_design_deliverables(self.workspace)
        self.run_dir = self.root / "run"
        self.run_dir.mkdir()

    def approved_state(self, command: str, *, extra_criteria: list[dict] | None = None) -> dict:
        method = f"Run `{command}` and confirm it exits 0."
        state = {
            "version": 3,
            "task_id": "t-arch",
            "task": "Design two services",
            "workspace": str(self.workspace),
            "run_dir": str(self.run_dir),
            "status": "RUNNING",
            "phase": "EXECUTING",
            "next_stage": "tester",
            "iteration": 1,
            "stages": [],
            "history": [],
            "acceptance_criteria": [],
            "answers": {},
            "user_events": [],
            "settings": {
                "joint_planning": True,
                "roles": {
                    "planner": {"engine": "codex", "model": "m-plan"},
                    "plan_reviewer": {"engine": "codex", "model": "m-review"},
                    "task_planner": {"engine": "codex", "model": "m-comp"},
                    "builder": {"engine": "codex", "model": "m-build"},
                    "tester": {"engine": "codex", "model": "m-test"},
                },
            },
        }
        initial_body = design_contract(method, command)
        if extra_criteria:
            for row in extra_criteria:
                initial_body["acceptance_criteria"].append(dict(row))
                initial_body["milestones"][0]["acceptance_criteria"].append(row["id"])
                initial_body["initial_task"]["acceptance_criteria"].append(row["id"])
        with patch.object(plan, "refuse_new_plan"):
            lifecycle.install_draft(state, initial_body, origin="planner_draft", queue_human=False)
        contract = state["goal_contract"]
        token = goals.token(contract)
        approval = {
            "kind": "goal_approval",
            "actor": "user_cli",
            "token": token,
            "at": "2026-12-16T00:00:00Z",
        }
        contract.update(approval_status="approved", approval_event=approval)
        state["user_events"].append(approval)
        state["current_task"] = {
            "id": "T1",
            "contract_hash": contract["hash"],
            "milestone_id": "M1",
            "kind": "implement",
            "objective": "Write design deliverables",
            "affected_paths": list(EXPECTED_DELIVERABLES),
            "acceptance_criteria": ["C1"],
            "validation_plan": [command],
            "source_revision": support.snapshot(self.workspace)["revision"],
        }
        return state

    def test_before_review_keeps_the_exact_approved_portable_inventory(self):
        state = self.approved_state(INLINE_INVENTORY)
        token = goals.token(state["goal_contract"])
        self.assertFalse(completion_result.before_review(state, "tester", self.workspace, self.run_dir))
        self.assertEqual("approved", state["goal_contract"]["approval_status"])
        self.assertEqual(token, goals.token(state["goal_contract"]))
        self.assertEqual([INLINE_INVENTORY], state["current_task"]["validation_plan"])

    def test_before_review_reopens_saved_unsafe_plan_preserving_candidate_work_and_requiring_fresh_approval(self):
        state = self.approved_state(UNSAFE_OS_WALK_CMD)
        before_files = {p: (self.workspace / p).read_bytes() for p in EXPECTED_DELIVERABLES}
        reopened = completion_result.before_review(state, "tester", self.workspace, self.run_dir)
        self.assertIs(True, reopened)
        self.assertEqual(("RUNNING", "draft_plan"), (state["status"], state["next_stage"]))
        self.assertEqual("draft", state["goal_contract"]["approval_status"])
        self.assertIsNone(state["goal_contract"]["approval_event"])
        # Stored contract text was NOT silently rewritten.
        self.assertIn(
            UNSAFE_OS_WALK_CMD, state["goal_contract"]["body"]["acceptance_criteria"][0]["verification_method"]
        )
        # Candidate work preserved untouched.
        self.assertEqual(before_files, {p: (self.workspace / p).read_bytes() for p in EXPECTED_DELIVERABLES})
        # Deterministic technical plan_defect recorded; zero human questions emitted.
        self.assertIsNone(human.current(state))
        self.assertEqual([], state.get("pending_questions", []))
        defects = [e for e in state["user_events"] if e.get("settled_as") == plan_defects.KIND]
        self.assertEqual(1, len(defects))
        self.assertIn("C1", defects[0]["plan_parts"])

        # After reopen, Planner cannot downgrade an approved executable check into pure unexecuted prose.
        prose_body = design_contract("Manually inspect that only four files exist.", PORTABLE_OS_WALK_CMD)
        with self.assertRaises(ValueError):
            lifecycle.install_draft(state, prose_body, origin="planner_draft", queue_human=False)
        self.assertEqual(1, state["goal_contract"]["revision"])

        # Planner CAN fix ONLY C1's verification_method to another executable command while keeping criterion verbatim;
        # the result stays a draft requiring plan review and fresh exact approval.
        fixed_body = design_contract(f"Run `{PORTABLE_OS_WALK_CMD}` and confirm it exits 0.", PORTABLE_OS_WALK_CMD)
        lifecycle.install_draft(state, fixed_body, origin="planner_draft", queue_human=False)
        self.assertEqual("draft", state["goal_contract"]["approval_status"])
        self.assertEqual(2, state["goal_contract"]["revision"])

    def test_reopened_revision_1_refuses_silently_rewording_approved_unrelated_criterion(self):
        # Approved Revision 1 (contract_history == []) with C1 (unsafe os.walk) and C2 (approved criterion citing sources).
        c2_sources = [{"source_id": "task:0", "quote": "Design two services"}]
        c2_orig = {
            "id": "C2",
            "criterion": "Include click_event.schema.json with required code field.",
            "verification_method": 'Run `python3 -c \'import json; d=json.load(open("architecture/contracts/click_event.schema.json")); assert "code" in d["required"]\'` and confirm exit 0.',
            "human_review": False,
            "sources": c2_sources,
        }
        state = self.approved_state(UNSAFE_OS_WALK_CMD, extra_criteria=[c2_orig])
        self.assertEqual([], state.get("contract_history", []))

        self.assertTrue(worktree_inventory.reopen(state))
        self.assertEqual([], state.get("contract_history", []))
        self.assertEqual("draft", state["goal_contract"]["approval_status"])

        # Attempting to reword unrelated approved criterion C2 (even while keeping its sources quote) MUST be refused!
        reworded_body = design_contract(f"Run `{PORTABLE_OS_WALK_CMD}` and confirm it exits 0.", PORTABLE_OS_WALK_CMD)
        reworded_body["acceptance_criteria"].append(
            {
                **c2_orig,
                "criterion": "Include any event schema file with optional fields.",
            }
        )
        reworded_body["milestones"][0]["acceptance_criteria"].append("C2")
        reworded_body["initial_task"]["acceptance_criteria"].append("C2")
        with self.assertRaises(ValueError):
            lifecycle.install_draft(state, reworded_body, origin="planner_draft", queue_human=False)
        self.assertEqual(1, state["goal_contract"]["revision"])

    def test_replay_skips_diagnose_command_on_ordinary_failing_unittest_but_runs_it_on_posix_shell_inventory(self):
        # 1. Ordinary failing unittest command (no `.git` in output) must NOT invoke diagnose_command.
        ws_unit = self.root / "case-unittest-fail"
        init_empty_repo(ws_unit)
        (ws_unit / "test_fail.py").write_text(
            "import unittest\nclass T(unittest.TestCase):\n    def test_boom(self):\n        self.assertEqual(1, 2)\n"
        )
        run_git(ws_unit, "add", "test_fail.py")
        run_git(ws_unit, "commit", "-qm", "add failing unittest")
        unit_cmd = f"{shlex.quote(sys.executable)} -m unittest test_fail"
        state_unit = self.approved_state(unit_cmd)
        state_unit["workspace"] = str(ws_unit)
        run_unit = self.run_dir / "replay-unittest"
        run_unit.mkdir()
        with patch.object(worktree_inventory, "diagnose_command", wraps=worktree_inventory.diagnose_command) as spy:
            with self.assertRaises(ValueError) as rejected:
                check_replay.replay(
                    [],
                    ws_unit,
                    run_unit,
                    {"output": "sol-unit.json", "source_revision": support.snapshot(ws_unit)["revision"]},
                    verify.scratch_run,
                    approved_state=state_unit,
                    timeout=60,
                )
            self.assertFalse(getattr(rejected.exception, "worktree_git_file", False))
            spy.assert_not_called()

        # 2. Obfuscated POSIX shell inventory check (not a recognized test runner) MUST still invoke diagnose_command.
        ws_sh = self.root / "case-posix-inventory"
        init_empty_repo(ws_sh)
        seed_design_deliverables(ws_sh)
        posix_cmd = 'sh -c \'n=0; for f in .* *; do [ -f "$f" ] && n=$((n+1)); done; [ "$n" -eq 0 ]\''
        state_sh = self.approved_state(posix_cmd)
        state_sh["workspace"] = str(ws_sh)
        run_sh = self.run_dir / "replay-posix"
        run_sh.mkdir()
        with patch.object(worktree_inventory, "diagnose_command", wraps=worktree_inventory.diagnose_command) as spy:
            with self.assertRaises(check_replay.PlannedCheckFailure) as rejected:
                check_replay.replay(
                    [],
                    ws_sh,
                    run_sh,
                    {"output": "sol-sh.json", "source_revision": support.snapshot(ws_sh)["revision"]},
                    verify.scratch_run,
                    approved_state=state_sh,
                    timeout=60,
                )
            self.assertTrue(getattr(rejected.exception, "worktree_git_file", False))
            spy.assert_called_once()

    def test_slipped_past_check_replay_classifies_worktree_git_defect_deterministically_and_reroutes(self):
        state = self.approved_state(SLIPPED_PAST_CMD)
        before_files = {p: (self.workspace / p).read_bytes() for p in EXPECTED_DELIVERABLES}
        record = {
            "stage": "tester",
            "role": "tester",
            "iteration": 1,
            "output": str(self.run_dir / "tester-01.json"),
            "events": str(self.run_dir / "tester-01.events"),
            "exit_code": 0,
            "source_revision": support.snapshot(self.workspace)["revision"],
        }
        Path(record["output"]).write_text("{}\n")
        Path(record["events"]).write_text("")
        with self.assertRaises(check_replay.PlannedCheckFailure) as rejected:
            check_replay.replay(
                [{"command": SLIPPED_PAST_CMD, "exit_code": 0, "evidence_ref": "event:a"}],
                self.workspace,
                self.run_dir,
                record,
                verify.scratch_run,
                approved_state=state,
                timeout=60,
            )
        self.assertTrue(getattr(rejected.exception, "worktree_git_file", False))
        # Rejection route reopens cleanly for bounded correction without sending Builder back or asking user.
        with self.assertRaises(runner.ReportRepairQueued):
            runner.reject_completed_stage(state, self.run_dir, record, rejected.exception)
        self.assertEqual(("RUNNING", "draft_plan"), (state["status"], state["next_stage"]))
        self.assertEqual("draft", state["goal_contract"]["approval_status"])
        self.assertEqual(before_files, {p: (self.workspace / p).read_bytes() for p in EXPECTED_DELIVERABLES})
        self.assertIsNone(human.current(state))

    def test_slipped_past_check_does_not_misclassify_genuine_extra_file_gitignore_or_missing_schema(self):
        for label, mutate in (
            ("fifth_file", lambda ws: (ws / "extra.py").write_text("x = 1\n")),
            ("changed_gitignore", lambda ws: (ws / ".gitignore").write_text("*.log\n")),
            ("missing_schema", lambda ws: (ws / "architecture/contracts/click_event.schema.json").unlink()),
        ):
            with self.subTest(case=label):
                ws = self.root / f"case-{label}"
                init_empty_repo(ws)
                seed_design_deliverables(ws)
                mutate(ws)
                state = self.approved_state(SLIPPED_PAST_CMD)
                state["workspace"] = str(ws)
                run_sub = self.run_dir / label
                run_sub.mkdir()
                with self.assertRaises(ValueError) as rejected:
                    check_replay.replay(
                        [],
                        ws,
                        run_sub,
                        {"output": f"sol-{label}.json", "source_revision": support.snapshot(ws)["revision"]},
                        verify.scratch_run,
                        approved_state=state,
                        timeout=60,
                    )
                self.assertFalse(getattr(rejected.exception, "worktree_git_file", False), label)

    def test_diagnose_command_preserves_real_git_state_so_git_checks_never_false_positive(self):
        # Commit .gitignore in the repo, then modify it in the working tree. Failing git checks MUST fail
        # identically in both materialized `.git/` dir and linked-worktree `.git` file (NEVER reopen plan!).
        ws = self.root / "case-git-diff"
        init_empty_repo(ws)
        (ws / ".gitignore").write_text("*.tmp\n")
        run_git(ws, "add", ".gitignore")
        run_git(ws, "commit", "-qm", "track gitignore")
        seed_design_deliverables(ws)
        (ws / ".gitignore").write_text("*.tmp\n*.log\n")

        git_checks = [
            ("git_diff_gitignore", "sh -c 'git diff --exit-code -- .gitignore'"),
            ("git_ls_files_gitignore", "sh -c 'test -z \"$(git ls-files .gitignore)\"'"),
            (
                "python_git_diff",
                shlex.join(
                    [sys.executable, "-c", "import subprocess; assert not subprocess.check_output(['git', 'diff'])"]
                ),
            ),
        ]
        for label, cmd in git_checks:
            with self.subTest(check=label):
                self.assertIsNone(worktree_inventory.diagnose_command(cmd, ws), f"{label} must not false-positive")
                state = self.approved_state(cmd)
                state["workspace"] = str(ws)
                run_sub = self.run_dir / f"git-{label}"
                run_sub.mkdir()
                with self.assertRaises(ValueError) as rejected:
                    check_replay.replay(
                        [],
                        ws,
                        run_sub,
                        {"output": f"sol-{label}.json", "source_revision": support.snapshot(ws)["revision"]},
                        verify.scratch_run,
                        approved_state=state,
                        timeout=60,
                    )
                self.assertFalse(getattr(rejected.exception, "worktree_git_file", False), label)

        # Non-idempotent commands creating a file once must run on isolated clean trees and never false-positive.
        non_idempotent = shlex.join([sys.executable, "-c", "open('once-marker.txt', 'x').write('ok')"])
        self.assertIsNone(worktree_inventory.diagnose_command(non_idempotent, ws))

    def test_diagnose_command_preserves_main_checkout_venv_in_linked_worktree(self):
        # Main repo has an ignored `.venv` with a custom marker module; linked task worktree inherits it.
        main_repo = self.root / "venv-main"
        init_empty_repo(main_repo)
        venv_bin = main_repo / ".venv" / "bin"
        venv_bin.mkdir(parents=True)
        marker_dir = main_repo / ".venv" / "marker_pkg"
        marker_dir.mkdir(parents=True)
        (marker_dir / "__init__.py").write_text("MARKER = 'from-main-venv'\n")
        wrapper = venv_bin / "python"
        wrapper.write_text(
            f"#!/bin/sh\nPYTHONPATH={shlex.quote(str(main_repo / '.venv'))}${{PYTHONPATH:+:$PYTHONPATH}} "
            f'exec {shlex.quote(sys.executable)} "$@"\n'
        )
        wrapper.chmod(0o755)
        linked = self.root / "venv-linked"
        run_git(main_repo, "worktree", "add", "--detach", str(linked))
        seed_design_deliverables(linked)
        cmd = "python -c " + shlex.quote(
            "import marker_pkg, os; assert marker_pkg.MARKER == 'from-main-venv'\n"
            "files = []\n"
            "for r, d, fs in os.walk('.'):\n"
            "    d[:] = [x for x in d if x not in ('.git', '.autocode', '.venv')]\n"
            "    files.extend(os.path.relpath(os.path.join(r, f), '.') for f in fs)\n"
            f"assert sorted(files) == {EXPECTED_DELIVERABLES!r}, sorted(files)\n"
        )
        diagnosed = worktree_inventory.diagnose_command(cmd, linked)
        self.assertIsNotNone(diagnosed, "diagnose_command must preserve main-checkout .venv inheritance")
        self.assertEqual(0, diagnosed["git_dir_exit_code"])
        self.assertNotEqual(0, diagnosed["git_file_exit_code"])

    def test_wait_for_user_does_not_intercept_genuine_product_replay_or_git_questions(self):
        # Genuine product/domain questions mentioning replay or linked worktrees MUST reach the user normally!
        product_questions = [
            (
                "event_replay_setup",
                {
                    "kind": "permission",
                    "discovered": "Event store retains stale snapshots before event replay",
                    "impact": "Snapshot state changes replay behavior",
                    "decision_needed": "Should the event replay setup clear stale snapshots before starting?",
                    "options": ["Clear stale snapshots", "Keep existing snapshots"],
                    "proposed_delta": "Update event replay CLI",
                },
            ),
            (
                "replay_harness_dry_run",
                {
                    "kind": "permission",
                    "discovered": "Users may want dry-run mode on the replay harness",
                    "impact": "CLI surface change",
                    "decision_needed": "Should the replay harness support --dry-run?",
                    "options": ["Add --dry-run", "Omit --dry-run"],
                    "proposed_delta": "Add CLI flag",
                },
            ),
            (
                "redis_customer_replay",
                {
                    "kind": "permission",
                    "discovered": "Redis holds cached customer projections",
                    "impact": "Affects running Redis state during customer event replay",
                    "decision_needed": "Authorize flushing Redis during clean replay of customer events?",
                    "options": ["Flush Redis first", "Keep cached keys"],
                    "proposed_delta": "Flush Redis before replay",
                },
            ),
            (
                "git_analyzer_worktree",
                {
                    "kind": "permission",
                    "discovered": "Target repositories may be linked git worktrees",
                    "impact": "Analyzer needs to follow gitdir pointer files",
                    "decision_needed": "Should our git analyzer resolve linked worktree .git pointer files?",
                    "options": ["Follow gitdir pointers", "Require regular .git directories"],
                    "proposed_delta": "Support linked worktrees in analyzer",
                },
            ),
        ]
        for label, req in product_questions:
            for check_label, check_cmd in (
                ("portable", PORTABLE_OS_WALK_CMD),
                ("unrelated_saved_unsafe", UNSAFE_OS_WALK_CMD),
            ):
                with self.subTest(question=label, check=check_label):
                    state = self.approved_state(check_cmd)
                    self.assertFalse(worktree_inventory.is_internal_replay_setup_request(req, state), label)
                    lifecycle.wait_for_user(
                        state,
                        req,
                        origin={"stage": "review_completion"},
                        next_stage="review_completion",
                    )
                    self.assertEqual("escalate", human.evaluate(state), label)
                    self.assertEqual("WAITING_FOR_USER", state["status"], label)

    def test_wait_for_user_intercepts_replay_setup_permission_question_and_prevents_permission_loop(self):
        state = self.approved_state(SLIPPED_PAST_CMD)
        before_files = {p: (self.workspace / p).read_bytes() for p in EXPECTED_DELIVERABLES}
        replay_permission = {
            "kind": "permission",
            "discovered": "AC10 os.walk inventory counted linked worktree .git file as a fifth deliverable",
            "impact": "Clean replay fails on .git in the scratch worktree",
            "decision_needed": "Authorize excluding .git from replay setup or waiving AC10 for this linked worktree?",
            "options": ["Adjust replay setup to ignore .git", "Waive AC10", "Keep paused"],
            "proposed_delta": "No product change; change replay setup only",
        }
        lifecycle.wait_for_user(
            state,
            replay_permission,
            origin={"stage": "review_completion"},
            next_stage="review_completion",
        )
        self.assertEqual("none", human.evaluate(state))
        self.assertNotEqual("WAITING_FOR_USER", state["status"])
        self.assertNotEqual("PAUSED_PERMISSION_LOOP", state["status"])
        self.assertEqual(("RUNNING", "draft_plan"), (state["status"], state["next_stage"]))
        self.assertEqual("draft", state["goal_contract"]["approval_status"])
        self.assertEqual([], state.get("pending_questions", []))
        self.assertEqual(before_files, {p: (self.workspace / p).read_bytes() for p in EXPECTED_DELIVERABLES})

        # Second time in the same round (bound already spent): stops cleanly at PAUSED_PLANNING_STALLED,
        # NEVER asks the person about replay setup or loops into PAUSED_PERMISSION_LOOP.
        state["goal_contract"].update(approval_status="approved", approval_event=state["user_events"][0])
        lifecycle.wait_for_user(
            state,
            replay_permission,
            origin={"stage": "review_completion"},
            next_stage="review_completion",
        )
        self.assertEqual("PAUSED_PLANNING_STALLED", state["status"])
        self.assertEqual([], state.get("pending_questions", []))
        self.assertIsNone(human.current(state))

    def test_wait_for_user_refuses_internal_replay_setup_permission_even_when_deliverable_has_real_defect(self):
        (self.workspace / "extra.py").write_text("x = 1\n")
        state = self.approved_state(PORTABLE_OS_WALK_CMD)
        replay_permission = {
            "kind": "permission",
            "discovered": "Replay worktree setup",
            "impact": "Clean replay in linked worktree failed on .git",
            "decision_needed": "Allow changing clean replay setup to remove the linked worktree .git file?",
            "options": ["Change replay setup", "Leave paused"],
            "proposed_delta": "No product change; change replay worktree setup",
        }
        with self.assertRaises(ValueError) as refused:
            lifecycle.wait_for_user(
                state,
                replay_permission,
                origin={"stage": "review_completion"},
                next_stage="review_completion",
            )
        self.assertIn("replay", str(refused.exception).lower())
        self.assertIsNone(human.current(state))


def _scripted_provider(script_path: Path, *, mode: str) -> None:
    """Write a self-contained fake `codex` executable for the public CLI flow tests."""
    script = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import json, os, shlex, subprocess, sys
        from pathlib import Path

        MODE = {mode!r}
        EXPECTED = {EXPECTED_DELIVERABLES!r}
        UNSAFE_CMD = {UNSAFE_OS_WALK_CMD!r}
        PORTABLE_CMD = {PORTABLE_OS_WALK_CMD!r}
        SLIPPED_CMD = {SLIPPED_PAST_CMD!r}
        STATE_LOG = Path(os.environ["AUTOCODE_TEST_COUNTER"])

        def bump(key):
            counts = json.loads(STATE_LOG.read_text()) if STATE_LOG.exists() else {{}}
            counts[key] = counts.get(key, 0) + 1
            STATE_LOG.write_text(json.dumps(counts))
            return counts[key]

        def main():
            args = sys.argv[1:]
            if args[:1] == ["--version"]:
                print("codex-cli 0.159.0")
                return
            if args[:2] == ["login", "status"]:
                print("Logged in using ChatGPT (offline fixture)")
                return
            if args[:2] == ["debug", "models"]:
                print(json.dumps({{"models": [{{"slug": "gpt-6.2-astra"}}, {{"slug": "gpt-6.2-sol"}}]}}))
                return
            print(json.dumps({{"type": "thread.started", "thread_id": "ses-worktree-4627"}}))
            out = Path(args[args.index("-o") + 1])
            schema = (
                json.loads(Path(args[args.index("--output-schema") + 1]).read_text())
                if "--output-schema" in args
                else {{}}
            )
            prompt = sys.stdin.read()
            payload = prompt.split("CURRENT HANDOFF DATA\\n", 1)[1] if "CURRENT HANDOFF DATA\\n" in prompt else "{{}}"
            data = json.loads(payload)
            stage = data.get("stage") or ""
            if not stage and data.get("report_repair"):
                stage = (data.get("original") or {{}}).get("stage", "") + "_report_repair"
            if not stage and "pending_report_repair" in data:
                stage = (data.get("pending_report_repair") or {{}}).get("original", {{}}).get("stage", "") + "_report_repair"
            if not stage and "repair_report" in (schema.get("properties") or {{}}):
                stage = "draft_plan_report_repair"
            if not stage and "contract" in (schema.get("properties") or {{}}):
                stage = "draft_plan"
            n = bump(stage)

            def make_sources():
                inventory = [
                    row for row in data.get("source_inventory") or []
                    if isinstance(row, dict) and row.get("id") and row.get("text")
                ]
                return [{{"source_id": row["id"], "quote": row["text"].strip()}} for row in inventory]

            def make_contract(cmd):
                contract = {{
                    "intended_outcome": "Deliver two-service architecture design files only",
                    "intended_user": "Architect",
                    "deliverables": EXPECTED,
                    "required_behaviors": ["Exactly four architecture JSON files delivered"],
                    "scope_exclusions": ["No application code"],
                    "constraints": ["Design only"],
                    "permission_boundaries": ["Write only under architecture/"],
                    "accepted_assumptions": [],
                    "delegated_decisions": [],
                    "open_blocking_questions": [],
                    "task_kind": "build",
                    "technical_approach": ["Write four JSON files under architecture/"],
                    "end_to_end_flow": ["Inspect four JSON deliverables"],
                    "important_failure_cases": ["Extra non-design file delivered"],
                    "acceptance_criteria": [
                        {{
                            "id": "C1",
                            "criterion": "Deliver only the four architecture design files and no application code.",
                            "verification_method": f"Run `{{cmd}}` and confirm exit 0.",
                            "human_review": False,
                            "sources": make_sources(),
                        }}
                    ],
                    "milestones": [
                        {{
                            "id": "M1",
                            "objective": "Write the four architecture JSON files.",
                            "affected_paths": EXPECTED,
                            "acceptance_criteria": ["C1"],
                            "depends_on": [],
                        }}
                    ],
                    "initial_task": {{
                        "objective": "Write the four architecture JSON files.",
                        "affected_paths": EXPECTED,
                        "kind": "implement",
                        "milestone_id": "M1",
                        "requirements": ["Deliver only the four architecture design files."],
                        "acceptance_criteria": ["C1"],
                        "validation_plan": [cmd],
                    }},
                }}
                cprops = ((schema.get("properties") or {{}}).get("contract") or {{}}).get("properties") or {{}}
                if cprops:
                    contract = {{k: v for k, v in contract.items() if k in cprops}}
                return contract

            def trim(obj):
                props = schema.get("properties") or {{}}
                return {{k: v for k, v in obj.items() if k in props}} if props else obj

            def emit_cmd(cmd_id, cmd):
                proc = subprocess.run(["/bin/sh", "-c", cmd], capture_output=True, text=True)
                print(json.dumps({{
                    "type": "item.completed",
                    "item": {{
                        "id": cmd_id,
                        "type": "command_execution",
                        "command": cmd,
                        "exit_code": proc.returncode,
                        "aggregated_output": (proc.stdout + proc.stderr)[-400:],
                    }},
                }}))
                return proc.returncode

            if stage == "recognize_workflow":
                result = trim({{
                    "kind": "design",
                    "confidence": "high",
                    "rationale": "Architecture-only design deliverables",
                    "delivery": "none",
                }})
            elif stage == "requirements_gather":
                result = trim({{
                    "summary": "Clear design request",
                    "intended_outcome": "Deliver four architecture design files",
                    "ready": True,
                    "required_behaviors": ["Exactly four architecture JSON files delivered"],
                    "constraints": ["Design only"],
                    "acceptance_tests": ["Only the four design JSON files exist"],
                    "source_refs": [],
                    "proposed_assumptions": [],
                    "open_questions": [],
                    "requirements": [],
                    "ignored_statements": [],
                    "conflicts": [],
                    "proposed_reframes": [],
                    "ignored_requirements": [],
                    "machine_resolutions": [],
                    "access_blockers": [],
                    "task_kind": "build",
                    "job": "build",
                    "design_document": "",
                    "workspace_scope": {{"spans_repositories": False, "external_parts": []}},
                    "clarity": "clear",
                }})
            elif stage in ("draft_plan", "draft_plan_report_repair"):
                if MODE == "preapproval":
                    cmd = UNSAFE_CMD if (stage == "draft_plan" and n == 1) else PORTABLE_CMD
                else:
                    cmd = SLIPPED_CMD if (stage == "draft_plan" and n == 1) else PORTABLE_CMD
                if "repair_report" in (schema.get("properties") or {{}}):
                    sha = ((data.get("rejected_report") or {{}}).get("sha256") or "")
                    result = {{
                        "repair_report": {{
                            "sha256": sha,
                            "edits": [
                                {{
                                    "op": "replace",
                                    "path": ["contract", "acceptance_criteria", 0, "verification_method"],
                                    "value_json": json.dumps(f"Run `{{cmd}}` and confirm exit 0."),
                                }},
                                {{
                                    "op": "replace",
                                    "path": ["contract", "initial_task", "validation_plan", 0],
                                    "value_json": json.dumps(cmd),
                                }},
                            ],
                        }}
                    }}
                else:
                    result = trim({{
                        "summary": "Drafted design plan",
                        "contract": make_contract(cmd),
                        "code_refs": [],
                        "alternatives": [],
                        "uncertainties": [],
                        "contract_changes": [],
                        "requirement_trace": [],
                        "conflict_resolutions": [],
                        "machine_resolutions": [],
                        "access_blockers": [],
                        "remediation_records": [],
                    }})
            elif stage == "review_plan":
                result = trim({{"summary": "Plan looks sound", "concerns": []}})
            elif stage == "revise_plan":
                result = trim({{
                    "summary": "Revised plan",
                    "contract": make_contract(PORTABLE_CMD),
                    "code_refs": [],
                    "responses": [],
                    "contract_changes": [],
                    "requirement_trace": [],
                    "conflict_resolutions": [],
                    "machine_resolutions": [],
                    "access_blockers": [],
                    "remediation_records": [],
                }})
            elif stage == "finalize_plan":
                result = trim({{
                    "summary": "Final plan ready",
                    "contract": make_contract(PORTABLE_CMD),
                    "decisions": [],
                    "contract_changes": [],
                    "conflict_resolutions": [],
                }})
            elif stage == "plan_task":
                contract = data.get("goal_contract") or {{}}
                body = contract.get("body") or {{}}
                method = ((body.get("acceptance_criteria") or [{{}}])[0]).get("verification_method") or ""
                if "`" in method:
                    cmds = [method.split("`", 2)[1]]
                else:
                    cmds = (body.get("initial_task") or {{}}).get("validation_plan") or [PORTABLE_CMD]
                result = trim({{
                    "contract_revision": contract.get("revision", 1),
                    "contract_hash": contract.get("hash", ""),
                    "task_id": (data.get("current_task") or {{}}).get("id", ""),
                    "status": "CONTINUE",
                    "next_objective": "Write the four architecture JSON files.",
                    "acceptance_criteria": [
                        {{**row, "status": "unverified", "evidence": ""}}
                        for row in data.get("acceptance_criteria") or []
                    ],
                    "next_task": {{
                        "kind": "implement",
                        "milestone_id": "M1",
                        "requirements": ["Deliver only the four architecture design files."],
                        "acceptance_criteria": ["C1"],
                        "validation_plan": cmds,
                        "findings": [],
                    }},
                    "findings": [],
                    "finding_dispositions": [],
                    "agreed_limitations": [],
                    "deferred_backlog": [],
                    "evidence": [],
                    "blocker": "",
                    "plan": ["Write the four design JSON files"],
                    "affected_paths": EXPECTED,
                    "user_request": {{
                        "kind": "none", "discovered": "", "impact": "",
                        "decision_needed": "", "options": [], "proposed_delta": "",
                    }},
                }})
            elif stage == "builder":
                arch = Path("architecture")
                already = all((Path(p)).is_file() for p in EXPECTED)
                if not already:
                    (arch / "contracts").mkdir(parents=True, exist_ok=True)
                    (arch / "components.json").write_text(json.dumps([{{"id": "link-service"}}, {{"id": "analytics-service"}}]) + "\\n")
                    (arch / "dependency_trace.json").write_text(json.dumps({{"edges": [["analytics-service", "link-service"]]}}) + "\\n")
                    (arch / "contracts" / "click_event.schema.json").write_text(
                        json.dumps({{"type": "object", "properties": {{"code": {{"type": "string"}}}}, "required": ["code"]}}) + "\\n"
                    )
                    (arch / "smoke.json").write_text(json.dumps({{"version": 1, "steps": []}}) + "\\n")
                rc = emit_cmd("b1", PORTABLE_CMD)
                emit_cmd("bdiff", "git diff")
                contract = data.get("goal_contract") or {{}}
                task = data.get("current_task") or {{}}
                result = trim({{
                    "contract_revision": contract.get("revision", 1),
                    "contract_hash": contract.get("hash", ""),
                    "task_id": task.get("id", ""),
                    "summary": "Created four design deliverables",
                    "changed_files": [] if already else EXPECTED,
                    "commands_run": [PORTABLE_CMD],
                    "results": [f"inventory exit={{rc}}"],
                    "remaining_risks": [],
                    "evidence_refs": ["event:b1"],
                    "addressed_requirements": task.get("requirements") or ["Deliver only the four architecture design files."],
                    "deferred_backlog": [],
                    "untested_behavior": [],
                    "recommended_checks": [PORTABLE_CMD],
                    "notes": f"exit={{rc}}",
                    "user_request": {{
                        "kind": "none", "discovered": "", "impact": "",
                        "decision_needed": "", "options": [], "proposed_delta": "",
                    }},
                }})
            elif stage == "tester_report_repair":
                if "repair_report" in (schema.get("properties") or {{}}):
                    sha = ((data.get("rejected_report") or {{}}).get("sha256") or "")
                    result = {{
                        "repair_report": {{
                            "sha256": sha,
                            "edits": [
                                {{
                                    "op": "replace",
                                    "path": ["summary"],
                                    "value_json": json.dumps(f"Re-reported after replay failure (attempt {{n}})"),
                                }}
                            ],
                        }}
                    }}
                else:
                    rej = data.get("rejected_report") or {{}}
                    rejected = rej.get("content") or (
                        json.loads(Path(rej["path"]).read_text()) if rej.get("path") and Path(rej["path"]).is_file() else {{}}
                    )
                    result = trim(dict(rejected, summary=f"Re-reported after replay failure (attempt {{n}})"))
            elif stage == "tester":
                contract = data.get("goal_contract") or {{}}
                task = data.get("current_task") or {{}}
                cmds = task.get("validation_plan") or [PORTABLE_CMD]
                cmd = cmds[0]
                if MODE == "tester_fail_permission" and cmd == SLIPPED_CMD:
                    # Simulate a Tester encountering the linked-worktree .git file failure directly.
                    print(json.dumps({{
                        "type": "item.completed",
                        "item": {{
                            "id": "t1",
                            "type": "command_execution",
                            "command": cmd,
                            "exit_code": 1,
                            "aggregated_output": "AssertionError: ['.git', 'architecture/components.json', ...]",
                        }},
                    }}))
                    rc = 1
                else:
                    rc = emit_cmd("t1", cmd)
                if rc == 0:
                    dispositions = [
                        {{"id": row["id"], "disposition": "resolved", "evidence": "event:t1"}}
                        for row in (data.get("open_findings") or [])
                        if isinstance(row, dict) and row.get("id")
                    ]
                    result = trim({{
                        "contract_revision": contract.get("revision", 1),
                        "contract_hash": contract.get("hash", ""),
                        "task_id": task.get("id", ""),
                        "verdict": "PASS",
                        "summary": "All design deliverables verified",
                        "checks_run": [cmd],
                        "unverified_criteria": [],
                        "finding_dispositions": dispositions,
                        "criterion_results": [
                            {{
                                "id": "C1",
                                "status": "PASS",
                                "probe_reason": "Design deliverable inventory check covering architecture/components.json",
                                "evidence_refs": ["event:t1"],
                            }}
                        ],
                        "checks": [{{"command": cmd, "exit_code": 0, "evidence_ref": "event:t1"}}],
                        "findings": [],
                        "deferred_backlog": [],
                        "changed_code_exceptions": [],
                        "mutation_exceptions": [],
                        "end_to_end_result": {{
                            "status": "PASS",
                            "summary": "Verified",
                            "evidence_refs": ["event:t1"],
                            "technical_result": None,
                            "pending_human_criteria": [],
                        }},
                        "user_request": {{
                            "kind": "none", "discovered": "", "impact": "",
                            "decision_needed": "", "options": [], "proposed_delta": "",
                        }},
                    }})
                else:
                    result = trim({{
                        "contract_revision": contract.get("revision", 1),
                        "contract_hash": contract.get("hash", ""),
                        "task_id": task.get("id", ""),
                        "verdict": "FAIL",
                        "summary": "Linked worktree .git file counted as fifth deliverable",
                        "checks_run": [cmd],
                        "unverified_criteria": [],
                        "finding_dispositions": [],
                        "criterion_results": [
                            {{
                                "id": "C1",
                                "status": "FAIL",
                                "probe_reason": "Design deliverable inventory check covering architecture/components.json",
                                "evidence_refs": ["event:t1"],
                            }}
                        ],
                        "checks": [{{"command": cmd, "exit_code": rc, "evidence_ref": "event:t1"}}],
                        "findings": [
                            {{
                                "id": "",
                                "severity": "high",
                                "finding": "Approved check counted linked worktree .git file as fifth deliverable",
                                "evidence": "event:t1",
                                "blocking": True,
                                "reproduction_steps": ["Run approved inventory check in linked worktree"],
                                "expected": "Only the four architecture JSON files are counted",
                                "actual": "Linked worktree .git file was counted as a fifth deliverable",
                                "why_it_matters": "Approved inventory check fails in linked worktree clean replay",
                                "suggested_correction": "Exclude exact .git entry whether file or directory",
                            }}
                        ],
                        "deferred_backlog": [],
                        "changed_code_exceptions": [],
                        "mutation_exceptions": [],
                        "end_to_end_result": {{
                            "status": "FAIL",
                            "summary": "Inventory failed on .git file",
                            "evidence_refs": ["event:t1"],
                            "technical_result": None,
                            "pending_human_criteria": [],
                        }},
                        "user_request": {{
                            "kind": "none", "discovered": "", "impact": "",
                            "decision_needed": "", "options": [], "proposed_delta": "",
                        }},
                    }})
            elif stage == "review_completion":
                contract = data.get("goal_contract") or {{}}
                validation = data.get("validation") or {{}}
                criteria_rows = data.get("acceptance_criteria") or [
                    {{"id": row["id"], "criterion": row["criterion"]}}
                    for row in ((contract.get("body") or {{}}).get("acceptance_criteria") or [])
                ]
                if validation.get("verdict") == "PASS":
                    result = trim({{
                        "contract_revision": contract.get("revision", 1),
                        "contract_hash": contract.get("hash", ""),
                        "task_id": (data.get("current_task") or {{}}).get("id", ""),
                        "status": "COMPLETE",
                        "next_objective": "",
                        "acceptance_criteria": [
                            {{"id": row["id"], "criterion": row["criterion"], "status": "verified", "evidence": "Validator executed portable inventory check"}}
                            for row in criteria_rows
                        ],
                        "next_task": {{
                            "kind": "none", "milestone_id": "", "requirements": [],
                            "acceptance_criteria": [], "validation_plan": [], "findings": [],
                        }},
                        "findings": [],
                        "finding_dispositions": [],
                        "agreed_limitations": [],
                        "deferred_backlog": [],
                        "evidence": ["Validator executed portable inventory check"],
                        "blocker": "",
                        "plan": [],
                        "affected_paths": [],
                        "recovery_change": None,
                        "source_verdict": {{"verdict": "PASS", "uncovered": [], "summary": "Verified"}},
                        "user_request": {{
                            "kind": "none", "discovered": "", "impact": "",
                            "decision_needed": "", "options": [], "proposed_delta": "",
                        }},
                    }})
                else:
                    result = trim({{
                        "contract_revision": contract.get("revision", 1),
                        "contract_hash": contract.get("hash", ""),
                        "task_id": (data.get("current_task") or {{}}).get("id", ""),
                        "status": "BLOCKED",
                        "next_objective": "Resolve replay worktree .git inventory mismatch",
                        "acceptance_criteria": [
                            {{"id": row["id"], "criterion": row["criterion"], "status": "unverified", "evidence": "event:t1"}}
                            for row in criteria_rows
                        ],
                        "next_task": {{
                            "kind": "none", "milestone_id": "", "requirements": [],
                            "acceptance_criteria": [], "validation_plan": [], "findings": [],
                        }},
                        "findings": [],
                        "finding_dispositions": [],
                        "agreed_limitations": [],
                        "deferred_backlog": [],
                        "evidence": ["event:t1"],
                        "blocker": "Approved inventory counts linked worktree .git file",
                        "plan": ["Settle replay setup"],
                        "affected_paths": [],
                        "recovery_change": None,
                        "source_verdict": {{"verdict": "FAIL", "uncovered": [], "summary": "Replay .git mismatch"}},
                        "user_request": {{
                            "kind": "permission",
                            "discovered": "Approved inventory check counts linked worktree .git file as fifth deliverable",
                            "impact": "Clean replay fails on .git in the scratch worktree",
                            "decision_needed": "Authorize excluding .git in clean replay setup for this linked worktree?",
                            "options": ["Adjust replay setup", "Keep paused"],
                            "proposed_delta": "No product change; change replay setup only",
                        }},
                    }})
            else:
                raise SystemExit(f"Unexpected scripted stage: {{stage!r}} error={{data.get('error')!r}}")

            out.write_text(json.dumps(result) + "\\n")
            print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 10, "output_tokens": 10}}}}))

        if __name__ == "__main__":
            main()
        """
    )
    script_path.write_text(script)
    script_path.chmod(0o755)


class PublicScriptedTaskFlowTests(unittest.TestCase):
    """End-to-end public CLI flows with a scripted provider on a two-service design task."""

    launch = cli_tests.SubprocessFlow.launch
    new_run_engine_args = cli_tests.SubprocessFlow.new_run_engine_args

    def setUp(self):
        cli_tests.SubprocessFlow.setUp(self)
        self.counter = self.root / "stage-counts.json"
        self.env["AUTOCODE_TEST_COUNTER"] = str(self.counter)

    def launch_cli(self, args, expected, *, in_place=True):
        cmd = [*self.entry, "--workspace", str(self.project)]
        if "--run-dir" not in args:
            cmd.extend(["--engine", "codex"])
            if in_place:
                cmd.append("--in-place")
        cmd.extend(args)
        result = subprocess.run(cmd, cwd=self.root, env=self.env, capture_output=True, text=True, timeout=240)
        self.assertEqual(expected, result.returncode, result.stdout + result.stderr)
        return result

    def find_run(self) -> Path:
        runs = sorted(self.project.rglob("state.json"))
        self.assertTrue(runs, f"expected a saved run under {self.project}")
        return runs[-1].parent

    def status(self, run: Path) -> dict:
        return json.loads(self.launch_cli(["--run-dir", str(run), "--status"], 0).stdout)["view"]

    def test_preapproval_refusal_repairs_unsafe_os_walk_before_approval_and_completes(self):
        _scripted_provider(self.root / "fixture-bin" / "codex", mode="preapproval")
        self.launch_cli(["Design two services", "--no-chat"], 2, in_place=True)
        run = self.find_run()
        view = self.status(run)
        self.assertEqual("AWAITING_GOAL_APPROVAL", view["status"], view)
        token = view["needs"]["token"]
        state = json.loads((run / "state.json").read_text())
        method = state["goal_contract"]["body"]["acceptance_criteria"][0]["verification_method"]
        self.assertIn(PORTABLE_OS_WALK_CMD, method, "unsafe os.walk must be repaired before plan approval")
        self.launch_cli(["--run-dir", str(run), "--approve-goal", token], 0)
        self.launch_cli(["--run-dir", str(run), "--no-chat"], 0)
        final_view = self.status(run)
        self.assertEqual("TASK_COMPLETE", final_view["status"], final_view)
        self.assertEqual("PASS", final_view["evidence"]["check_replay"]["verdict"])

    def test_already_approved_slipped_past_check_recovers_without_permission_loop_and_preserves_work(self):
        _scripted_provider(self.root / "fixture-bin" / "codex", mode="slipped_past")
        # Run in a regular checkout (in_place=True, `.git` is a directory) so the slipped-past check passes
        # in the Tester's workspace and fails only in AutoCode's linked-worktree clean replay!
        self.launch_cli(["Design two services", "--no-chat"], 2, in_place=True)
        run = self.find_run()
        first_view = self.status(run)
        self.assertEqual("AWAITING_GOAL_APPROVAL", first_view["status"], first_view)
        first_token = first_view["needs"]["token"]
        self.launch_cli(["--run-dir", str(run), "--approve-goal", first_token], 0)

        # Execution builds the 4 files, hits the linked-worktree .git defect, classifies it
        # deterministically, NEVER emits a replay-setup permission question, and reopens for fresh approval.
        self.launch_cli(["--run-dir", str(run), "--no-chat"], 2)
        second_view = self.status(run)
        self.assertNotEqual("PAUSED_PERMISSION_LOOP", second_view["status"], second_view)
        self.assertNotEqual("permission", (second_view.get("needs") or {}).get("resolver_scope"), second_view)
        self.assertEqual("AWAITING_GOAL_APPROVAL", second_view["status"], second_view)
        second_token = second_view["needs"]["token"]
        self.assertNotEqual(first_token, second_token, "revised plan must require a fresh exact approval token")

        state = json.loads((run / "state.json").read_text())
        ws = Path(state["workspace"])
        for rel in EXPECTED_DELIVERABLES:
            self.assertTrue((ws / rel).is_file(), f"candidate deliverable {rel} must be preserved across reopen")

        # Approve the fresh exact plan token and finish cleanly.
        self.launch_cli(["--run-dir", str(run), "--approve-goal", second_token], 0)
        self.launch_cli(["--run-dir", str(run), "--no-chat"], 0)
        final_view = self.status(run)
        self.assertEqual("TASK_COMPLETE", final_view["status"], final_view)
        self.assertEqual("PASS", final_view["evidence"]["check_replay"]["verdict"])

    def test_already_approved_tester_fail_and_completion_permission_recovers_without_permission_loop(self):
        _scripted_provider(self.root / "fixture-bin" / "codex", mode="tester_fail_permission")
        # Run in a real linked task worktree (in_place=False) so `.git` is a regular file in the workspace.
        self.launch_cli(["Design two services", "--no-chat"], 2, in_place=False)
        run = self.find_run()
        first_view = self.status(run)
        self.assertEqual("AWAITING_GOAL_APPROVAL", first_view["status"], first_view)
        first_token = first_view["needs"]["token"]
        self.launch_cli(["--run-dir", str(run), "--approve-goal", first_token], 0)

        # Builder writes 4 files -> Tester reports FAIL on .git -> Completion Reviewer emits BLOCKED permission
        # asking about replay setup -> runner intercepts it deterministically, NEVER asks the user a permission
        # question, preserves candidate files, and reopens for fresh approval.
        self.launch_cli(["--run-dir", str(run), "--no-chat"], 2)
        second_view = self.status(run)
        self.assertNotEqual("PAUSED_PERMISSION_LOOP", second_view["status"], second_view)
        self.assertNotEqual("WAITING_FOR_USER", second_view["status"], second_view)
        self.assertNotEqual("permission", (second_view.get("needs") or {}).get("resolver_scope"), second_view)
        self.assertEqual("AWAITING_GOAL_APPROVAL", second_view["status"], second_view)
        second_token = second_view["needs"]["token"]
        self.assertNotEqual(first_token, second_token, "revised plan must require a fresh exact approval token")

        state = json.loads((run / "state.json").read_text())
        ws = Path(state["workspace"])
        for rel in EXPECTED_DELIVERABLES:
            self.assertTrue((ws / rel).is_file(), f"candidate deliverable {rel} must be preserved across reopen")

        # Approve the fresh exact plan token and finish cleanly.
        self.launch_cli(["--run-dir", str(run), "--approve-goal", second_token], 0)
        self.launch_cli(["--run-dir", str(run), "--no-chat"], 0)
        final_view = self.status(run)
        self.assertEqual("TASK_COMPLETE", final_view["status"], final_view)
        self.assertEqual("PASS", final_view["evidence"]["check_replay"]["verdict"])


if __name__ == "__main__":
    unittest.main()
