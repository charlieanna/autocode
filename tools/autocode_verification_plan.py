"""Executable commands and prerequisites from an approved verification plan.

Natural-language methods stay with the Validator. Commands are plain shell
commands or backtick snippets explicitly requested for execution. Quoted
documentation examples are not commands. Depends only on the standard library
and the exit-expectation helper. refuse_new_plan asks /bin/sh, the replay's
shell, to parse a new plan's commands (sh -n), which runs none of them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_prompts as prompts
except ImportError:
    import autocode_prompts as prompts


import ast
import fnmatch
import hashlib
import json
import os
import re
import shlex
import subprocess
from pathlib import Path, PurePosixPath

try:
    from . import autocode_brief_obligations as brief_obligations
    from . import autocode_command_supervision as command_supervision
    from . import autocode_risk_obligations as risk_obligations
    from . import autocode_toolchain as toolchain
    from . import autocode_toolchain_requirements as toolchain_requirements
    from . import autocode_verification_expectations as expectations
    from . import autocode_verification_schedule as schedule
except ImportError:
    import autocode_brief_obligations as brief_obligations
    import autocode_command_supervision as command_supervision
    import autocode_risk_obligations as risk_obligations
    import autocode_toolchain as toolchain
    import autocode_toolchain_requirements as toolchain_requirements
    import autocode_verification_expectations as expectations
    import autocode_verification_schedule as schedule


class PlannedCheckFailure(ValueError):
    """An approved plan check failed independent clean replay; a report repair cannot change it."""

    command: str | None = None  # the failing command and its output tail, set by autocode_check_replay
    tail: str = ""  # and read by autocode_planned_check_rework
    worktree_git_file: bool = False  # set by autocode_check_replay when linked-worktree .git file is the sole cause


class ReportedCheckFailure(ValueError):
    """A check a reviewer reported as passing failed independent clean replay; only a stage that can run
    commands can cite another one."""

    command: str | None = None  # the failing command and its output tail, set by autocode_check_replay
    tail: str = ""  # and read by autocode_reported_check_rerun


# Plain text (no backticks) is a command only when all of it is one: prose after a command makes the whole
# method prose, left to the Validator. Live bugfix-trivial runs (Claude models, 2026-09-30) approved
# "python3 -m unittest -v passes; Validator reads the diff" and "Run python3 -m unittest -v via capture and
# read the diff"; the runner replayed each sentence as a shell command, it could never pass, and the run paused.
PROSE = re.compile(
    r"[;,]|(?:^|\s)(?:and|or|then|via|passes|pass|reads?|should|must|the|with|using|while|which|"
    r"that|from|in|on|at|for|of|each|after|before|confirms?|verif(?:y|ies)|inspects?|shows?|prints?|outputs?|returns?)(?=\s|$)",
    re.IGNORECASE,
)
# A sentence rather than a command: a word ending in a colon ("from repo root: 2 tests OK") or a closing period after a
# word ("... tests OK."). A live parallel-diamond plan wrote "Run python3 -m unittest integration.test_check from repo
# root: 2 tests OK." and the runner replayed it whole; unittest read "from", "repo" and "OK." as modules (2026-10-01).
# A lone "." argument ("-t .") and a path ending in dots are not matched.
SENTENCE = re.compile(r"\w:(?:\s|$)|[A-Za-z0-9_)]\.$")
# An unquoted "(" that does not open $(...) is shell syntax no plain command uses: a note such as "(all 10 pass)".
# A live to-do run approved "python3 -m unittest test_todo -v (all 10 pass)" as a check, the replay ran it whole
# (Syntax error: "(" unexpected) and rejected every Validator report until the run stopped (2026-10-04).
NOTE = re.compile(r"(?<!\$)\(")
QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")
# `python3 -c doing a topological sort` is prose: the code after -c is one quoted argument, and unquoted code
# followed by more words is a sentence. A live architecture run approved it as AC3's method, the runner replayed
# it as a command (NameError), and the run paused (2026-09-30); another wrote `python3 -c: Kahn topological sort`.
UNQUOTED_CODE = re.compile(r"\s-c:|\s-c\s+[^\s'\"]\S*\s+\S")

RUNNERS = frozenset(
    {
        "pytest",
        "npm",
        "npx",
        "yarn",
        "pnpm",
        "go",
        "cargo",
        "ruby",
        "bundle",
        "node",
        "deno",
        "bun",
        "uv",
        "make",
        "cmake",
        "ctest",
        "dotnet",
        "mvn",
        "gradle",
        "php",
        "phpunit",
        "composer",
        "perl",
        "prove",
        "sh",
        "bash",
    }
)
# `env NAME=value ... COMMAND` with literal values: the one way a check sets its own environment, the
# form autocode_go_tests.parse already reads (a Go repository under a go.work needs GOWORK=off, #2503).
ENV_WORDS = toolchain.ENV_WORDS
ASSIGNMENT = toolchain.ASSIGNMENT


# Every command in backticks in a check plan is replayed as a check that must exit 0 unless its exit status is
# declared (assertion_commands). A live repair task's validation plan named usage errors in backticks and said
# "check that each exits 2", so its Validator could never pass (2026-10-06).
EXPECTED_FAILURE_RULE = prompts.get("fragments/verification-plan/expected-failure-rule.md")

# Clean replay refuses a Validator check that runs git status (autocode_check_replay.WORKTREE_STATE). Live design
# plans told the Validator to run one anyway, in the contract and in the Completion Reviewer's and Resolver's
# tasks, and the replay refused every report that obeyed (#185, 2026-10-07). This pattern is narrower than the
# replay's because it reads prose: git, its global options (-C PATH, --no-pager), then the status subcommand, also
# as a Python argument list ('git','status'); never "git diff --stat ... app/status.py" or "the exit status". It
# cannot tell an instruction from a prohibition ("do not run git status"), so the rule says not to name it at all.
_ARG_SEP = r"""(?:\s+|['"]\s*,\s*['"])"""
# -c VALUE and -C PATH take only their own branch: were -c also a plain option, a run of them would have 2**n parses.
GIT_STATUS = re.compile(
    rf"""\bgit(?:{_ARG_SEP}(?:-c{_ARG_SEP}[^\s'",]+|-(?!c{_ARG_SEP})-?[a-z][\w-]*(?:=[^\s'",]+)?))*"""
    rf"""{_ARG_SEP}status\b""",
    re.IGNORECASE,
)
GIT_STATUS_RULE = prompts.get("fragments/verification-plan/git-status-rule.md")

# The replay runs every planned command as SHELL -c COMMAND (autocode_command_supervision.run, through
# autocode_verify.run_command; a recognized test command only gets result options added). A live Completion Reviewer
# wrote python3 -c "... '```python' ..." as a next_task step: inside double quotes a backtick starts a command
# substitution, every replay stopped at "Syntax error: EOF in backquote substitution", every Validator report
# citing it was refused, and the run paused at PAUSED_INVALID_OUTPUT (djtwgjcl, 2026-10-07).
# The shell that parses a plan is the one the replay runs (bash when installed, #1110), so its error is the replay's.
SHELL = command_supervision.shell()
SHELL_SYNTAX_RULE = prompts.get("fragments/verification-plan/shell-syntax-rule.md")
WORKTREE_GIT_METADATA_RULE = prompts.get("fragments/verification-plan/worktree-git-metadata-rule.md")


def _shell_segments(command: str, directory: str) -> list[tuple[str, list[str]]]:
    """Track literal directory changes on successful shell chains, without running the plan."""
    if unwrapped := expectations.unwrapped(command):
        command = unwrapped[0]
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return []
    segments: list[tuple[str, list[str]]] = []
    current: list[str] = []
    cwd, previous = directory, ""
    for token in [*tokens, ";"]:
        if token not in (";", "&", "|", "&&", "||"):
            current.append(token)
            continue
        if current:
            segments.append((cwd, current))
        if current[:1] == ["cd"]:
            target = current[1] if len(current) == 2 else ""
            if previous in ("", "&&") and token == "&&" and re.fullmatch(r"[\w.][\w./ @+-]*", target):
                cwd = os.path.normpath(os.path.join(cwd, target))
                if ".." in PurePosixPath(cwd).parts:
                    cwd = "."
            else:
                cwd = "."
        elif token != "&&":
            cwd = directory
        current, previous = [], token
    return segments


def _find_or_branches(tokens: list[str]) -> list[list[str]]:
    branches: list[list[str]] = []
    current: list[str] = []
    depth = 0
    for tok in tokens:
        if tok == "(":
            depth += 1
            current.append(tok)
        elif tok == ")":
            depth = max(0, depth - 1)
            current.append(tok)
        elif depth == 0 and tok in ("-o", "-or"):
            if current:
                branches.append(current)
                current = []
        else:
            current.append(tok)
    if current:
        branches.append(current)
    return branches


def _find_worktree_git_problem(words: list[str], directory: str) -> str:
    """Return a refusal reason when ``find`` inventories repo-root files without excluding a `.git` file."""
    idx = 1
    while idx < len(words) and words[idx] in ("-H", "-L", "-P", "-E", "-X", "-d", "-s", "-x"):
        idx += 1
    starts: list[str] = []
    while idx < len(words) and not words[idx].startswith("-") and words[idx] not in ("!", "(", ")"):
        starts.append(words[idx])
        idx += 1
    if not any(os.path.normpath(os.path.join(directory, path)) in (".", "/") for path in starts or ["."]):
        return ""
    excludes_exact_git = False
    excludes_git_dir_only = False
    positive_non_git_filter = False
    type_f = False
    type_d = False
    for branch in _find_or_branches(words[idx:]):
        depth = 0
        is_prune = False
        top_type_d = False
        neg = False
        pos = 0
        while pos < len(branch):
            tok = branch[pos]
            if tok == "(":
                depth += 1
                neg = False
            elif tok == ")":
                depth = max(0, depth - 1)
                neg = False
            elif depth == 0 and tok in ("!", "-not"):
                neg = True
            elif depth == 0 and tok == "-prune":
                is_prune = True
                neg = False
            elif depth == 0 and tok == "-type" and pos + 1 < len(branch):
                if not neg and branch[pos + 1] == "d":
                    top_type_d = True
                neg = False
                pos += 2
                continue
            else:
                neg = False
            pos += 1
        if is_prune:
            # Prune branches exclude entries (never positive filters). A `-type d` in the branch or arm
            # restricts pruning to directories only, leaving a linked-worktree `.git` file unpruned.
            arms: list[list[str]] = [[]]
            for tok in branch:
                if tok in ("-o", "-or"):
                    arms.append([])
                elif tok not in ("(", ")"):
                    arms[-1].append(tok)
            for arm in arms:
                arm_type_d = top_type_d or any(
                    arm[i] == "-type"
                    and i + 1 < len(arm)
                    and arm[i + 1] == "d"
                    and (i == 0 or arm[i - 1] not in ("!", "-not"))
                    for i in range(len(arm))
                )
                pos = 0
                while pos < len(arm):
                    tok = arm[pos]
                    if tok in ("-name", "-iname") and pos + 1 < len(arm):
                        pat = arm[pos + 1].lower() if tok == "-iname" else arm[pos + 1]
                        if pat == ".git":
                            if arm_type_d:
                                excludes_git_dir_only = True
                            else:
                                excludes_exact_git = True
                        pos += 2
                        continue
                    if tok in ("-path", "-ipath", "-wholename", "-iwholename") and pos + 1 < len(arm):
                        norm = arm[pos + 1].lower() if tok.startswith("-i") else arm[pos + 1]
                        if norm in (".git", "./.git", "*/.git"):
                            if arm_type_d:
                                excludes_git_dir_only = True
                            else:
                                excludes_exact_git = True
                        elif ".git/" in norm:
                            excludes_git_dir_only = True
                        pos += 2
                        continue
                    pos += 1
            continue
        negated = False
        pos = 0
        while pos < len(branch):
            tok = branch[pos]
            if tok in ("!", "-not"):
                negated = True
                pos += 1
                continue
            if tok in ("-o", "-or", "-a", "-and", "(", ")"):
                negated = False
                pos += 1
                continue
            if tok in ("-name", "-iname") and pos + 1 < len(branch):
                pat = branch[pos + 1]
                norm = pat.lower() if tok == "-iname" else pat
                if norm == ".git" and negated:
                    excludes_exact_git = True
                elif not negated and not fnmatch.fnmatchcase(".git", norm):
                    positive_non_git_filter = True
                negated = False
                pos += 2
                continue
            if tok in ("-path", "-ipath", "-wholename", "-iwholename") and pos + 1 < len(branch):
                pat = branch[pos + 1]
                norm = pat.lower() if tok.startswith("-i") else pat
                if norm in (".git", "./.git", "*/.git") and negated:
                    excludes_exact_git = True
                elif ".git/" in norm and negated:
                    excludes_git_dir_only = True
                elif not negated and not (fnmatch.fnmatchcase("./.git", norm) or fnmatch.fnmatchcase(".git", norm)):
                    positive_non_git_filter = True
                negated = False
                pos += 2
                continue
            if tok in ("-regex", "-iregex") and pos + 1 < len(branch):
                if not negated:
                    flags = re.IGNORECASE if tok == "-iregex" else 0
                    try:
                        pat_re = re.compile(branch[pos + 1], flags)
                    except re.error:
                        pat_re = None
                    if pat_re is not None and not (pat_re.fullmatch("./.git") or pat_re.fullmatch(".git")):
                        positive_non_git_filter = True
                negated = False
                pos += 2
                continue
            if tok == "-type" and pos + 1 < len(branch):
                if not negated and branch[pos + 1] == "f":
                    type_f = True
                elif not negated and branch[pos + 1] == "d":
                    type_d = True
                negated = False
                pos += 2
                continue
            negated = False
            pos += 1
    if excludes_exact_git or positive_non_git_filter or (type_d and not type_f and not excludes_git_dir_only):
        return ""
    if excludes_git_dir_only or type_f:
        return "inventories repo-root files with `find` without excluding `.git` as a file (linked worktrees store `.git` as a file)"
    return ""


def _is_repo_root_expr(
    node: ast.AST | None, directory: str, *, os_names: set[str], path_names: set[str], pathlib_names: set[str]
) -> bool:
    if node is None:
        return directory == "."
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return os.path.normpath(os.path.join(directory, node.value.strip())) == "."
    if isinstance(node, ast.Attribute) and node.attr == "curdir" and isinstance(node.value, ast.Name):
        return directory == "." and node.value.id in os_names
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Name) and func.id == "str" and len(node.args) == 1:
            return _is_repo_root_expr(
                node.args[0], directory, os_names=os_names, path_names=path_names, pathlib_names=pathlib_names
            )
        if isinstance(func, ast.Attribute) and func.attr == "getcwd" and isinstance(func.value, ast.Name):
            return directory == "." and func.value.id in os_names
        if isinstance(func, ast.Attribute) and func.attr == "cwd":
            return directory == "." and (
                (isinstance(func.value, ast.Name) and func.value.id in path_names)
                or (
                    isinstance(func.value, ast.Attribute)
                    and func.value.attr == "Path"
                    and isinstance(func.value.value, ast.Name)
                    and func.value.value.id in pathlib_names
                )
            )
        is_path_ctor = (isinstance(func, ast.Name) and func.id in path_names) or (
            isinstance(func, ast.Attribute)
            and func.attr == "Path"
            and isinstance(func.value, ast.Name)
            and func.value.id in pathlib_names
        )
        if is_path_ctor:
            return _is_repo_root_expr(
                node.args[0] if node.args else None,
                directory,
                os_names=os_names,
                path_names=path_names,
                pathlib_names=pathlib_names,
            )
    return False


def _const_strings(node: ast.AST) -> set[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        out: set[str] = set()
        for elt in node.elts:
            out.update(_const_strings(elt))
        return out
    return set()


def _name_ids(node: ast.AST) -> set[str]:
    return {sub.id for sub in ast.walk(node) if isinstance(sub, ast.Name)}


def _is_dirs_only_node(node: ast.AST, dirs_vars: set[str]) -> bool:
    if not dirs_vars:
        return False
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        target = node.targets[0]
        if isinstance(target, ast.Name) and target.id in dirs_vars:
            return True
        if isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name) and target.value.id in dirs_vars:
            return True
    if (
        isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp))
        and node.generators
        and isinstance(node.generators[0].iter, ast.Name)
        and node.generators[0].iter.id in dirs_vars
    ):
        return True
    if isinstance(node, ast.For) and isinstance(node.iter, ast.Name) and node.iter.id in dirs_vars:
        return True
    if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
        func = node.value.func
        if (
            isinstance(func, ast.Attribute)
            and func.attr in ("remove", "clear", "pop")
            and isinstance(func.value, ast.Name)
            and func.value.id in dirs_vars
        ):
            return True
    return (
        isinstance(node, ast.If)
        and bool(_name_ids(node.test) & dirs_vars)
        and all(_is_dirs_only_node(child, dirs_vars) for child in node.body + node.orelse)
    )


def _expr_excludes_git(expr: ast.AST, *, keep: bool, dirs_vars: set[str], root_vars: set[str]) -> bool:
    """Polarity-aware check: whether ``expr`` (used to keep when ``keep=True``, or skip when ``keep=False``) excludes `.git`."""
    if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not):
        return _expr_excludes_git(expr.operand, keep=not keep, dirs_vars=dirs_vars, root_vars=root_vars)
    if isinstance(expr, ast.BoolOp):
        if isinstance(expr.op, ast.And):
            check = any if keep else all
        else:
            check = all if keep else any
        return check(_expr_excludes_git(v, keep=keep, dirs_vars=dirs_vars, root_vars=root_vars) for v in expr.values)
    if isinstance(expr, ast.Compare) and len(expr.ops) == 1:
        op = expr.ops[0]
        positive_op = isinstance(op, (ast.Eq, ast.In))
        negative_op = isinstance(op, (ast.NotEq, ast.NotIn))
        if not (positive_op or negative_op):
            return False
        parts = (expr.left, expr.comparators[0])
        vals = _const_strings(parts[0]) | _const_strings(parts[1])
        names = _name_ids(expr)
        # Exact `.git` check on file/path/parts (never matching `dirs`-only or `root`-only checks like `'.git' in root`).
        if ".git" in vals and names and not (names <= (dirs_vars | root_vars)):
            return negative_op if keep else positive_op
        # Skipping repo-root directory entries altogether (`if root == '.': continue` or `if root != '.': ...`).
        if root_vars and names and names <= root_vars and any(v in (".", "./") for v in vals):
            return negative_op if keep else positive_op
        # Suffix check (`Path('.git').suffix == ""`, so keeping a nonempty suffix excludes `.git`).
        if (
            vals
            and "" not in vals
            and any(isinstance(sub, ast.Attribute) and sub.attr == "suffix" for sub in ast.walk(expr))
        ):
            return positive_op if keep else negative_op
        return False
    if isinstance(expr, ast.Call):
        func = expr.func
        if isinstance(func, ast.Attribute):
            if func.attr == "endswith" and expr.args:
                vals = _const_strings(expr.args[0])
                if vals and all(val and not ".git".endswith(val) for val in vals):
                    return keep
            if func.attr == "startswith" and expr.args:
                vals = _const_strings(expr.args[0])
                if vals and all(val and not val.startswith(".") for val in vals):
                    return keep  # keeping only a non-dot prefix (`f.startswith('architecture')`)
            if func.attr in ("fnmatch", "fnmatchcase") and len(expr.args) >= 2:
                vals = _const_strings(expr.args[1])
                if vals and all(not fnmatch.fnmatchcase(".git", val) for val in vals):
                    return keep
    return False


def _excludes_git_on_files(tree: ast.AST, dirs_vars: set[str], root_vars: set[str]) -> bool:
    """Whether non-assert code filters exact `.git` on files/paths or restricts files positively."""
    stack: list[ast.AST] = [tree]
    while stack:
        node = stack.pop()
        if isinstance(node, ast.Assert) or _is_dirs_only_node(node, dirs_vars):
            continue
        if isinstance(node, ast.comprehension):
            if isinstance(node.iter, ast.Name) and node.iter.id in dirs_vars:
                continue
            if any(
                _expr_excludes_git(clause, keep=True, dirs_vars=dirs_vars, root_vars=root_vars) for clause in node.ifs
            ):
                return True
        elif isinstance(node, ast.If):
            skip_body = bool(node.body) and isinstance(node.body[-1], ast.Continue)
            skip_else = bool(node.orelse) and isinstance(node.orelse[-1], ast.Continue)
            if skip_body and not node.orelse:
                if _expr_excludes_git(node.test, keep=False, dirs_vars=dirs_vars, root_vars=root_vars):
                    return True
            elif (skip_else or not node.orelse) and _expr_excludes_git(
                node.test, keep=True, dirs_vars=dirs_vars, root_vars=root_vars
            ):
                return True
        stack.extend(ast.iter_child_nodes(node))
    return False


def _uses_startswith_dot_git(tree: ast.AST, dirs_vars: set[str]) -> bool:
    stack: list[ast.AST] = [tree]
    while stack:
        node = stack.pop()
        if isinstance(node, ast.Assert) or _is_dirs_only_node(node, dirs_vars):
            continue
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "startswith"
            and node.args
            and ".git" in _const_strings(node.args[0])
        ):
            return True
        stack.extend(ast.iter_child_nodes(node))
    return False


def _python_worktree_git_problem(code: str, directory: str) -> str:
    """Return a refusal reason when inline Python inventories repo-root files without excluding a `.git` file."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return ""
    os_names: set[str] = set()
    walk_names: set[str] = set()
    listing_names: dict[str, str] = {}
    path_names: set[str] = set()
    pathlib_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                bound = alias.asname or alias.name
                if alias.name == "os":
                    os_names.add(bound)
                elif alias.name == "pathlib":
                    pathlib_names.add(bound)
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                bound = alias.asname or alias.name
                if node.module == "os":
                    if alias.name == "walk":
                        walk_names.add(bound)
                    elif alias.name in ("listdir", "scandir"):
                        listing_names[bound] = alias.name
                elif node.module == "pathlib" and alias.name == "Path":
                    path_names.add(bound)
    root_kwargs = {"os_names": os_names, "path_names": path_names, "pathlib_names": pathlib_names}

    def is_root_walk(call: ast.AST) -> bool:
        if not isinstance(call, ast.Call):
            return False
        func = call.func
        is_walk = (isinstance(func, ast.Name) and func.id in walk_names) or (
            isinstance(func, ast.Attribute)
            and func.attr == "walk"
            and isinstance(func.value, ast.Name)
            and func.value.id in os_names
        )
        return is_walk and bool(call.args) and _is_repo_root_expr(call.args[0], directory, **root_kwargs)

    def is_root_listing(call: ast.AST) -> str:
        if not isinstance(call, ast.Call):
            return ""
        func = call.func
        entrypoint = listing_names.get(func.id, "") if isinstance(func, ast.Name) else ""
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id in os_names:
            entrypoint = func.attr
        if entrypoint in ("listdir", "scandir"):
            arg = call.args[0] if call.args else None
            return f"os.{entrypoint}" if _is_repo_root_expr(arg, directory, **root_kwargs) else ""
        if isinstance(func, ast.Attribute) and func.attr in ("iterdir", "glob", "rglob"):
            if not _is_repo_root_expr(func.value, directory, **root_kwargs):
                return ""
            if func.attr in ("glob", "rglob"):
                if not call.args or not (
                    isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str)
                ):
                    return ""
                pat = call.args[0].value
                parts = PurePosixPath(pat).parts
                leaf = parts[-1] if parts else pat
                parent_wild = all(part in (".", "*", "**") for part in parts[:-1])
                if not (parent_wild and fnmatch.fnmatchcase(".git", leaf)):
                    return ""
            return f"Path.{func.attr}"
        return ""

    dirs_vars: set[str] = set()
    root_vars: set[str] = set()
    walk_found = False
    listing_kind = ""
    # Bind each comprehension filter to the listing it consumes, even inside an assert.
    # A comparison in the expected result or diagnostic is not a filter on other listings.
    filtered: set[ast.AST] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.comprehension) and node.ifs and (kind := is_root_listing(node.iter)):
            # Only listdir yields strings. A Path or DirEntry always differs from the string '.git'.
            target = _name_ids(node.target)
            if kind != "os.listdir" and any(
                any(isinstance(side, ast.Name) and side.id in target for side in (cmp.left, *cmp.comparators))
                and any(".git" in _const_strings(side) for side in (cmp.left, *cmp.comparators))
                for clause in node.ifs
                for cmp in ast.walk(clause)
                if isinstance(cmp, ast.Compare)
            ):
                return f"compares a `{kind}` entry directly with `.git` instead of checking its name"
            if not _uses_startswith_dot_git(node, dirs_vars) and any(
                target == _name_ids(clause)
                and _expr_excludes_git(clause, keep=True, dirs_vars=dirs_vars, root_vars=root_vars)
                for clause in node.ifs
            ):
                filtered.add(node.iter)
        if isinstance(node, (ast.For, ast.comprehension)) and is_root_walk(node.iter):
            walk_found = True
            if isinstance(node.target, (ast.Tuple, ast.List)) and len(node.target.elts) == 3:
                if isinstance(node.target.elts[0], ast.Name):
                    root_vars.add(node.target.elts[0].id)
                if isinstance(node.target.elts[1], ast.Name):
                    dirs_vars.add(node.target.elts[1].id)
        elif isinstance(node, ast.Call):
            if is_root_walk(node):
                walk_found = True
            elif node not in filtered and (kind := is_root_listing(node)):
                listing_kind = listing_kind or kind

    if not walk_found and not listing_kind:
        return ""
    if _uses_startswith_dot_git(tree, dirs_vars):
        return "uses `startswith('.git')`, which hides `.gitignore` instead of excluding exact `.git`"
    if _excludes_git_on_files(tree, dirs_vars, root_vars):
        return ""
    if walk_found:
        return "walks the repository root with `os.walk` without excluding `.git` from files (in a linked worktree `.git` is a regular file, not a directory)"
    return f"inventories repository-root entries with `{listing_kind}` without excluding exact `.git` (linked worktrees store `.git` as a file)"


def worktree_git_file_problem(command: str, *, directory: str = ".") -> str:
    """Return a refusal reason when ``command`` inventories repo-root files in a way that fails on a linked worktree's `.git` file."""
    for cwd, segment in _shell_segments(command, directory):
        words = toolchain.program_words(segment)
        if not words:
            continue
        name = PurePosixPath(words[0]).name
        if name in ("sh", "bash") and "-c" in words[1:]:
            c_idx = words.index("-c", 1)
            if c_idx + 1 < len(words) and (problem := worktree_git_file_problem(words[c_idx + 1], directory=cwd)):
                return problem
        elif re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", name) and "-c" in words[1:]:
            c_idx = words.index("-c", 1)
            if c_idx + 1 < len(words) and (problem := _python_worktree_git_problem(words[c_idx + 1], cwd)):
                return problem
        elif name == "find":
            if problem := _find_worktree_git_problem(words, cwd):
                return problem
    return ""


def _inventory_candidates(text: str, planned: list[str]) -> list[str]:
    """Commands and backtick snippets in ``text`` checked for linked-worktree `.git` inventory bugs."""
    candidates = list(planned)
    snippets = [match.group(1).strip() for match in re.finditer(r"`([^`]+)`", text) if match.group(1).strip()]
    for snippet in snippets:
        if snippet not in candidates:
            candidates.append(snippet)
    if not candidates and text.strip():
        candidates.append(text.strip())
    return candidates


def worktree_git_inventory_problems(body, *, task=None) -> list[tuple[str, str, str]]:
    """Return ``(part_id, command, problem)`` for worktree-unsafe repo-root file inventories in ``body`` (and optional ``task``)."""
    if not isinstance(body, dict):
        return []
    rows: list[tuple[str, str]] = []
    for row in body.get("acceptance_criteria") or []:
        if isinstance(row, dict) and row.get("verification_method"):
            rows.append((str(row.get("id") or "acceptance_criteria"), str(row["verification_method"])))
    for candidate_task in (body.get("initial_task"), task):
        if isinstance(candidate_task, dict):
            part = str(candidate_task.get("milestone_id") or "initial_task")
            for step in candidate_task.get("validation_plan") or []:
                rows.append((part, str(step)))
    found: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str]] = set()
    for part, method in rows:
        try:
            planned = commands(method)
        except ValueError:
            planned = []
        for command in _inventory_candidates(method, planned):
            if (part, command) in seen:
                continue
            if problem := worktree_git_file_problem(command):
                seen.add((part, command))
                found.append((part, command, problem))
    return found


def refuse_worktree_git_inventory(body) -> None:
    """Raise ValueError when any verification method or initial_task step in ``body`` is unsafe on a linked worktree `.git` file."""
    found = worktree_git_inventory_problems(body)
    if not found:
        return
    details = "; ".join(f"{part} `{_shown(command)}` ({problem})" for part, command, problem in found)
    raise ValueError(f"{details}. {WORKTREE_GIT_METADATA_RULE}")


def task_rows(task, name):
    """A task's rows the Validator follows, labelled for refuse_new_plan: (validation_plan steps, requirements).

    The replay runs the commands of the steps (approved_commands); the requirements are only read.
    """
    task = task or {}
    return tuple(
        [(f"{name}.{field}", text) for text in task.get(field) or []] for field in ("validation_plan", "requirements")
    )


def shell_error(command, *, timeout=5):
    """The replay shell's own error line when it cannot parse ``command``, else "".

    ``sh -n`` reads the command without running any of it, so nothing here touches files or the network.
    """
    try:
        words = shlex.split(command)
    except ValueError:
        words = []
    scripts = [command]
    if len(words) > 2 and PurePosixPath(words[0]).name == "sh" and words[1] == "-c":
        # Its own sh parses this script when the check runs: an author's sh -c '...' or the wrapper
        # expectations.wrapped puts around a planned command that must exit non-zero.
        scripts.append(words[2])
    for script in scripts:
        try:
            parsed = subprocess.run(
                [SHELL, "-n", "-c", script],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=timeout,
                cwd="/",
                env={"PATH": os.defpath, "LC_ALL": "C"},
            )
        except (OSError, ValueError, subprocess.SubprocessError):
            # Fail open: a shell that cannot be started (no /bin/sh, no process slot, a NUL byte in the
            # command) or that does not answer in time says nothing about the command. The replay still
            # reports a command it cannot run.
            return ""
        if parsed.returncode > 0:
            lines = [line.strip() for line in parsed.stderr.splitlines() if line.strip()]
            return lines[0][:300] if lines else f"{SHELL} -n exited {parsed.returncode}"
    return ""


def _shown(text):
    return text if len(text) <= 240 else text[:237] + "..."


def refuse_new_plan(steps, requirements=()):
    """Refuse a new plan with every row that names git status or plans a command /bin/sh cannot parse.

    ``steps`` and ``requirements`` are (where, text) rows: steps are the rows whose commands the replay runs (a
    criterion's verification_method, a task's validation_plan step, a progressive check's method), requirements
    are only read by the Validator. Each is checked for git status (GIT_STATUS_RULE); only the commands that
    commands() extracts from a step are parsed (SHELL_SYNTAX_RULE), never prose. Callers pass only what an
    author has just written (a draft contract, a Completion Reviewer's or Resolver's next_task, a new
    progressive proposal), so the author gets a report repair. An approved contract, an assigned task or a
    saved progressive plan is never checked here again: a run saved before these rules keeps them.
    """
    named, unparsable, worktree_unsafe, errors = [], [], [], {}
    for where, text, replayed in [(*row, True) for row in steps] + [(*row, False) for row in requirements]:
        text = str(text)
        try:
            planned = commands(text)
        except ValueError:  # a malformed exit declaration is refused where commands are checked, not here
            planned = []
        if any(GIT_STATUS.search(part) for part in (text, *planned)):
            named.append(f"{where} `{_shown(text)}`")
        for command in planned if replayed else ():
            if command not in errors:
                errors[command] = shell_error(command)
            if errors[command]:
                unparsable.append(f"{where} `{_shown(text)}` ({errors[command]})")
                break
        if replayed:
            for candidate in _inventory_candidates(text, planned):
                if problem := worktree_git_file_problem(candidate):
                    worktree_unsafe.append(f"{where} `{_shown(text)}` ({problem})")
                    break
    # Every row at once: live plans named git status in two or more, and a repair that fixed only the one named
    # would spend the report's repairs one row at a time.
    problems = []
    if named:
        problems.append(
            "; ".join(named) + (" name" if len(named) > 1 else " names") + " git status. " + GIT_STATUS_RULE
        )
    if unparsable:
        problems.append(
            "; ".join(unparsable)
            + f" cannot be parsed by {SHELL}, so "
            + ("they" if len(unparsable) > 1 else "it")
            + " can never run. "
            + SHELL_SYNTAX_RULE
        )
    if worktree_unsafe:
        problems.append("; ".join(worktree_unsafe) + ". " + WORKTREE_GIT_METADATA_RULE)
    if problems:
        raise ValueError(" ".join(problems))


def executable(text):
    text = text.strip()
    try:
        words = shlex.split(text)
    except ValueError:
        return False
    if not words:
        return False
    if words[0] in ENV_WORDS or ASSIGNMENT.fullmatch(words[0]):
        # `env NAME=value RUNNER` and the shell's own `NAME=value RUNNER` both run RUNNER (#4015).
        rest = toolchain.program_words(words)
        assigned = len(words) - len(rest) - (words[0] in ENV_WORDS)
        return assigned > 0 and bool(rest) and executable(shlex.join(rest))
    name = PurePosixPath(words[0]).name
    if name == "autocode":
        return words[1:2] == ["visual-check"]  # a check, not permission to launch another task run
    if name in ("sh", "bash") or re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", name):
        return not UNQUOTED_CODE.search(text)
    return name in RUNNERS


_PHASE_CHECK = re.compile(r"^\[(baseline|candidate) exit (-?\d+)\]\s+`([^`]+)`$", re.IGNORECASE)
_LEGACY_BASELINE = re.compile(
    r"\b(?:before|prior to)\s+(?:applying\s+|making\s+)?(?:any\s+|the\s+)?"
    r"(?:(?:production|source|code)\s+)?(?:edits?|changes?|fix|implementation|fixing)\b"
    r"|\bon\s+(?:the\s+)?(?:baseline|(?:base|original|unchanged|unmodified)\s+(?:code|source|revision|commit|tree))\b",
    re.IGNORECASE,
)
_LEGACY_CANDIDATE = re.compile(r"\b(?:after|before and after|candidate|finished code|with the fix)\b", re.IGNORECASE)


def phase_check(method, *, runs=None):
    """Return the phase, raw command and exit of an explicit or saved baseline check."""
    text = str(method).strip()
    accepts = runs or executable
    if tagged := _PHASE_CHECK.fullmatch(text):
        phase, code, command = tagged.groups()
        command = command.strip()
        if not accepts(command):
            raise ValueError(f"Unrecognized {phase} check command: {command!r}")
        return phase.lower(), command, int(code)
    prose = re.sub(r"`[^`]*`", "", text)
    if _LEGACY_BASELINE.search(prose) and not _LEGACY_CANDIDATE.search(prose):
        raw = _commands(text, accepts)
        if len(raw) == 1 and (check := expectations.unwrapped(raw[0])):
            return "baseline", *check
    return None


def commands(method, *, runs=None):
    """The commands a verification method asks to be run. ``runs`` says which text is a command, in place of
    ``executable``: a caller that only looks for a command to try (autocode_plan_command_roles) asks the
    machine instead of the list of runners."""
    if check := phase_check(method, runs=runs):
        phase, command, code = check
        return [command] if phase == "baseline" else expectations.wrapped([command], [code])
    return _commands(str(method).strip(), runs or executable)


def _commands(text, runs):
    snippets = list(re.finditer(r"`([^`]+)`", text))
    if snippets:
        result, previous = [], 0
        for snippet in snippets:
            prefix = text[previous : snippet.start()].strip()
            requested = (not prefix and not result) or bool(
                re.search(r"\b(?:runs?|executes?|invokes?)\s*$", prefix, re.IGNORECASE)
            )
            requested |= bool(result) and prefix.lower() in ("and", ",", ", and")
            command = snippet.group(1).strip()
            if requested and runs(command):
                result.append(command)
            previous = snippet.end()
        return expectations.assertion_commands(text, result)
    if text.lower().startswith("run "):
        text = text[4:].strip()
    bare = QUOTED.sub("", text)
    return [text] if runs(text) and not any(p.search(bare) for p in (PROSE, SENTENCE, NOTE)) else []


def _approved_methods(state: RunState, progressive_context):
    """Select ordinary checks or the authoritative, normalized cumulative checklist.

    The caller supplies progressive_state.context(state); proposals and tentative
    future checks are never read here. Invalid required checks fail closed.
    """
    body = (state.get("goal_contract") or {}).get("body") or {}
    task = state.get("current_task") or {}
    ids = set(task.get("acceptance_criteria") or [])
    methods = list(task.get("validation_plan") or [])
    if progressive_context:
        required = progressive_context.get("required_checks")
        if not isinstance(required, list) or not required:
            raise ValueError("Progressive verification requires a nonempty cumulative required_checks set")
        for check in required:
            extracted = commands(check.get("method", "")) if isinstance(check, dict) else []
            if not extracted:
                raise ValueError(f"Progressive required check has no executable command: {check!r}")
            methods.append(check["method"])
        methods += [check["method"] for check in product_checks(body, required)]
        return methods
    methods += toolchain_requirements.initial_validation(state)
    methods += [
        row.get("verification_method", "")
        for row in body.get("acceptance_criteria") or []
        if not row.get("human_review") and (not ids or row.get("id") in ids)
    ]
    return methods


def approved_commands(state: RunState, *, progressive_context=None):
    return list(
        dict.fromkeys(
            command
            for method in _approved_methods(state, progressive_context)
            if not ((spec := phase_check(method)) and spec[0] == "baseline")
            for command in commands(method)
        )
    )


def baseline_checks(state: RunState, *, progressive_context=None):
    return list(
        dict.fromkeys(
            (spec[1], spec[2])
            for method in _approved_methods(state, progressive_context)
            if (spec := phase_check(method)) and spec[0] == "baseline"
        )
    )


def candidate_assertions(state: RunState, *, progressive_context=None):
    explicit = {
        command
        for method in _approved_methods(state, progressive_context)
        if (spec := phase_check(method)) and spec[0] == "candidate"
        for command in expectations.wrapped([spec[1]], [spec[2]])
    }
    return explicit | {
        command
        for command in approved_commands(state, progressive_context=progressive_context)
        if expectations.unwrapped(command)
    }


def launch_commands(state: RunState, *, progressive_context=None):
    """All declared commands whose tools must work before a contained stage."""
    result = approved_commands(state, progressive_context=progressive_context)
    result.extend(command for command, _exit in baseline_checks(state, progressive_context=progressive_context))
    regression = state.get("settings", {}).get("regression") or {}
    result.extend(regression[key] for key in ("test_command", "regression_command") if regression.get(key))
    return list(dict.fromkeys(result))


def check_kind(method):
    """The approved method's intent, never a claim inferred from a successful exit."""
    return {
        "compile": "compile",
        "suite": "full_suite",
        "test": "named_regression",
        "guard": "named_guard",
    }.get(str(method).strip().partition(":")[0].lower(), "command")


def command_kind(state: RunState, command, *, progressive_context=None):
    """Resolve explicit intent for this exact command; a test obligation always outranks compilation."""
    body = (state.get("goal_contract") or {}).get("body") or {}
    task = state.get("current_task") or {}
    selected = set(task.get("acceptance_criteria") or [])
    methods = list(task.get("validation_plan") or []) + [
        row.get("verification_method", "")
        for row in body.get("acceptance_criteria") or []
        if not row.get("human_review") and (not selected or row.get("id") in selected)
    ]
    if progressive_context:
        methods += [row["method"] for row in progressive_context.get("required_checks", [])]
    kinds = {check_kind(method) for method in methods if command in commands(method)}
    regression = state.get("settings", {}).get("regression") or {}
    if command == regression.get("test_command"):
        kinds.add("full_suite")
    if command == regression.get("regression_command"):
        kinds.add("named_regression")
    return next(
        (kind for kind in ("named_regression", "named_guard", "full_suite", "compile") if kind in kinds), "command"
    )


def obligations(state: RunState, *, progressive_context=None):
    """Project the plan before approval without inventing executable coverage.

    Selectors and natural-language claims are declarations, not collected test
    IDs. Only a subsequent runner receipt can attest inventory/environment.
    This projection never changes an approved command or execution obligation.
    """
    contract = state.get("goal_contract") or {}
    body = contract.get("body") or {}
    task = state.get("current_task") or body.get("initial_task") or {}
    selected = set(task.get("acceptance_criteria") or [])
    criteria = body.get("acceptance_criteria") or []
    checks = []
    for row in criteria:
        method = row.get("verification_method", "")
        checks.append(
            {
                "criterion_ids": [row["id"]],
                "criterion_identity": hashlib.sha256(
                    json.dumps(row, sort_keys=True, separators=(",", ":")).encode()
                ).hexdigest(),
                "commands": commands(method) if not row.get("human_review") else [],
                "due_in_current_task": not selected or row["id"] in selected,
                "purpose": "human_review" if row.get("human_review") else "approved_acceptance",
                "claim": row.get("criterion"),
                "method": method,
                "check_kind": check_kind(method),
                "collected_test_ids": None,
                "environment": None,
                "uncertainty": ["Test inventory and execution conditions require runner collection"],
            }
        )
    for method in task.get("validation_plan") or []:
        checks.append(
            {
                "criterion_ids": sorted(selected),
                "commands": commands(method),
                "purpose": "approved_task_check",
                "claim": method,
                "check_kind": check_kind(method),
                "collected_test_ids": None,
                "environment": None,
                "uncertainty": ["Exact CID-to-test coverage is not declared by a command string"],
            }
        )
    for check in checks:
        check["collection_recipe"] = [
            {
                "command": command,
                "collector": schedule.collection_kind(command),
                "minimum_tests": 0
                if check["check_kind"] == "compile"
                else 1
                if check["check_kind"] in ("full_suite", "named_regression", "named_guard")
                or schedule.collection_kind(command)
                else None,
                "require_complete_ids_for_reuse": check["check_kind"] != "compile",
            }
            for command in check["commands"]
        ]
        check["environment"] = "runner_clean_copy"
    recipe_complete = bool(checks) and all(
        check["commands"] and all(row["collector"] for row in check["collection_recipe"]) for check in checks
    )
    original_brief = {
        "supported_syntax": "Explicit Python CLI one-per-line output format with successful exit",
        "inventory": brief_obligations.inventory(state),
        "protected_manifest": body.get(brief_obligations.KEY),
        "scope": "Current criterion slice during build; every observation on the current source before completion",
    }
    lifecycle_risks = {
        "supported_protocols": "Source-declared Python lease fencing and transactional outbox recovery; "
        "a three-interpreter race when the source states atomicity under contention",
        "inventory": risk_obligations.inventory(state),
        "protected_manifest": body.get(risk_obligations.KEY),
        "scope": "Only disclosed API lifecycle promises; current slice then whole-product clean replay",
    }
    return {
        "contract_hash": contract.get("hash"),
        "checks": checks,
        "original_brief": original_brief,
        "lifecycle_risks": lifecycle_risks,
        "required_commands": approved_commands(
            {**state, "current_task": task}, progressive_context=progressive_context
        ),
        "required_commands_scope": "current_task",
        "phases": [
            "builder_feedback",
            "runner_regression",
            "independent_clean_replay",
            "visual_acceptance",
            "mandatory_final_execution",
        ],
        "environment_recipe": {
            "runner_clean_copy": {
                "cwd": "repository root in a fresh source copy",
                "source": "full current source snapshot",
                "environment": "credential-scrubbed inherited environment; CI=1; PYTHONDONTWRITEBYTECODE=1",
                "dependencies": "project dependencies; virtualenv may be linked from the main checkout",
                "fixtures": "source and copied generated/vendor inputs; explicit seed variables are identity-bound",
                "reuse": "only named Python collectors with a fully hashed virtualenv; global runtimes execute fresh",
                "parallel": False,
                "attested": False,
            }
        },
        "plan_recipe_complete": recipe_complete,
        "execution_inventory_complete": False,
        "policy": "No phase substitutes for another. Approved commands still execute. Reuse is limited "
        "to completed runner proof of the identical check in the same validation obligation.",
        "complete": False,
        "uncertainty": [
            "No preapproval runner-collected test inventory or environment attestation is implied by this declaration"
        ],
    }


def repetitions(state: RunState, *, progressive_context=None):
    """Explicit repeated invocations remain obligations, not cache duplicates."""
    body = (state.get("goal_contract") or {}).get("body") or {}
    task = state.get("current_task") or {}
    selected = set(task.get("acceptance_criteria") or [])
    methods = list(task.get("validation_plan") or []) + [
        row.get("verification_method", "")
        for row in body.get("acceptance_criteria") or []
        if not row.get("human_review") and (not selected or row.get("id") in selected)
    ]
    if progressive_context:
        methods += [row["method"] for row in progressive_context.get("required_checks", [])]
    else:
        methods += toolchain_requirements.initial_validation(state)
    result: dict = {}
    for method in methods:
        extracted = commands(method)
        # Count repeated snippets in one instruction, not the same command
        # cited by two criteria. No fuzzy command equivalence is used.
        count = 2 if re.search(r"\b(?:twice|two times)\b", re.sub(r"`[^`]*`", "", method), re.I) else 1
        for command in extracted:
            result[command] = max(result.get(command, 1), extracted.count(command), count)
    return result


def product_checks(body, required_checks):
    """Retain prescribed product commands once their full-verification target is due.

    Contribution-only slices do not bring future product commands forward.
    Explicit original methods cannot disappear merely because a slice declares
    a different demonstration. Prose methods remain with the independent
    Validator, as on the ordinary path; no command is guessed from them.
    """
    due = {
        criterion
        for check in required_checks
        if check.get("relation") == "fully_verify"
        for criterion in check.get("criterion_ids", [])
    }
    checks = []
    for criterion in body.get("acceptance_criteria", []):
        method = criterion.get("verification_method", "")
        if criterion["id"] not in due or criterion.get("human_review") or not commands(method):
            continue
        represented = {
            command
            for check in required_checks
            if criterion["id"] in check.get("criterion_ids", [])
            for command in commands(check.get("method", ""))
        }
        if set(commands(method)) <= represented:
            continue
        identity = hashlib.sha256(json.dumps(criterion, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        checks.append(
            {
                "id": "contract-" + identity[:24],
                "method": method,
                "relation": "fully_verify",
                "criterion_ids": [criterion["id"]],
                "origin": "product_contract",
            }
        )
    return checks


def package_markers(command):
    """Markers required by unittest discovery with an explicit top-level directory."""
    try:
        words = shlex.split(command)
    except ValueError:
        return []
    if not any(words[i : i + 2] == ["-m", "unittest"] and "discover" in words[i + 2 :] for i in range(len(words) - 2)):
        return []
    options = {"start": ".", "top": None}
    for i, word in enumerate(words):
        for key, flags in (("start", ("-s", "--start-directory")), ("top", ("-t", "--top-level-directory"))):
            if word in flags and i + 1 < len(words):
                options[key] = words[i + 1]
            for flag in flags:
                if word.startswith(flag + "="):
                    options[key] = word[len(flag) + 1 :]
                elif len(flag) == 2 and word.startswith(flag) and word != flag:
                    options[key] = word[2:]
    if options["top"] is None:
        return []
    start, top = PurePosixPath(options["start"]), PurePosixPath(options["top"])
    if start.is_absolute() or top.is_absolute() or ".." in start.parts or ".." in top.parts:
        return []
    try:
        relative = start.relative_to(top)
    except ValueError:
        return []
    return [str(top.joinpath(*relative.parts[:i], "__init__.py")) for i in range(1, len(relative.parts) + 1)]


def require_scaffolding(workspace, paths, methods):
    """Refuse an impossible assignment before approval; never expand its scope."""
    if not workspace:
        return
    for method in methods:
        for command in commands(method):
            for marker in package_markers(command):
                if (Path(workspace) / marker).is_file():
                    continue
                if any(marker == root.rstrip("/") or marker.startswith(root.rstrip("/") + "/") for root in paths):
                    continue
                raise ValueError(
                    f"Verification command `{command}` requires {marker}, which does not exist and "
                    "is outside affected_paths. Assign the package marker explicitly or use a test "
                    "command compatible with the approved scope before asking for approval."
                )


def scaffolding_refusal(workspace, body) -> str | None:
    """The scaffolding refusal ``validate_body`` raises for a plan body, as ``autocode report-check`` reads it (#4220).

    Calls the same ``require_scaffolding`` rule for the initial task and each milestone with the paths and
    methods the gate uses, so a finished draft catches an impossible package-marker assignment before it is
    submitted and the runner pays a full re-draft. A pure function of the body and workspace; no model call.
    """
    if not isinstance(body, dict):
        return None
    criteria = [row for row in body.get("acceptance_criteria") or [] if isinstance(row, dict)]
    assignments = []
    first = body.get("initial_task")
    if isinstance(first, dict) and not (first.get("kind") == "none" and body.get("open_blocking_questions")):
        assignments.append((first.get("affected_paths") or [], first.get("validation_plan") or []))
    for milestone in body.get("milestones") or []:
        if not isinstance(milestone, dict):
            continue
        covered = set(milestone.get("acceptance_criteria") or [])
        methods = [row.get("verification_method", "") for row in criteria if row.get("id") in covered]
        assignments.append((milestone.get("affected_paths") or [], methods))
    for paths, methods in assignments:
        try:
            require_scaffolding(workspace, paths, methods)
        except ValueError as exc:
            return str(exc)
    return None
