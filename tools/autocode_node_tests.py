"""Named proof from Node's built-in test runner, independent of its display reporters.

The bundled reporter consumes TestsStream events, never test stdout. Only a
complete, balanced stream with matching final counts can provide named proof.
Unsupported shell wrappers keep their normal exit-code-only behavior.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

try:
    from . import autocode_command_receipt as command_receipt
    from . import autocode_npm_scripts as npm_scripts
    from . import autocode_repeated_tests as repeated_tests
    from . import autocode_shell_syntax as shell_syntax
    from . import autocode_util as util
except ImportError:
    import autocode_command_receipt as command_receipt
    import autocode_npm_scripts as npm_scripts
    import autocode_repeated_tests as repeated_tests
    import autocode_shell_syntax as shell_syntax
    import autocode_util as util

VALUE_OPTIONS = {
    "--require",
    "-r",
    "--import",
    "--conditions",
    "-C",
    "--loader",
    "--experimental-loader",
    "--test-concurrency",
    "--test-name-pattern",
    "--test-skip-pattern",
    "--test-timeout",
    "--test-isolation",
    "--experimental-test-isolation",
    "--test-shard",
    "--test-global-setup",
    "--test-coverage-branches",
    "--test-coverage-functions",
    "--test-coverage-lines",
    "--test-coverage-exclude",
    "--test-coverage-include",
    "--unhandled-rejections",
}
FLAG_OPTIONS = {
    "--test",
    "--test-only",
    "--test-force-exit",
    "--no-warnings",
    "--no-deprecation",
    "--enable-source-maps",
    "--experimental-strip-types",
    "--no-strip-types",
    "--experimental-transform-types",
    "--experimental-test-coverage",
    "--experimental-test-module-mocks",
    "--experimental-vm-modules",
}


def _split_command(command) -> tuple[list[str], list[str]] | None:
    """(env prefix words, node words) for a direct or ``env``-prefixed ``node --test`` invocation."""
    if not isinstance(command, str):
        return None
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    if shell_syntax.outside_quotes(command, ";&|<>`$()\n\r"):
        return None
    offset = shell_syntax.literal_prefix(words, npm_scripts.ENV_WORDS)
    if any(word.startswith("NODE_OPTIONS=") for word in words[:offset]):
        return None  # NODE_OPTIONS can inject --test-reporter, --watch, --eval, or unknown options
    prefix, tail = words[:offset], words[offset:]
    if len(tail) < 2 or Path(tail[0]).name not in ("node", "node.exe") or "--test" not in tail:
        return None
    if any(
        word.startswith(("--test-reporter", "--watch", "--eval", "--print"))
        or word in ("-e", "-p", "-i", "--interactive")
        for word in tail[1:]
    ):
        return None
    # --test after the end-of-options marker or a script name is just a script argument.
    index = 1
    while index < len(tail):
        word = tail[index]
        if word == "--test":
            return prefix, tail
        if word in VALUE_OPTIONS:
            if index + 1 == len(tail) or tail[index + 1].startswith("-"):
                return None
            index += 2
            continue
        if word in FLAG_OPTIONS or ("=" in word and word.split("=", 1)[0] in VALUE_OPTIONS):
            index += 1
            continue
        # An unknown option may consume --test as its value. A script or --
        # makes it a script argument, so neither supplies a test collector.
        return None
    return None


def command_words(command, tree=None):
    """A direct node --test invocation whose reporter the runner can safely own."""
    del tree
    found = _split_command(command)
    return [*found[0], *found[1]] if found else None


@dataclass(frozen=True)
class Invocation:
    node: str
    arguments: tuple[str, ...]
    command: str
    prefix: tuple[str, ...] = ()

    def targeted(self, files):
        """Retain the trusted runtime and options when selecting changed tests.

        Unknown option arity or options after a path cannot safely be rewritten.
        Keep the original suite in that case; it must still report named tests.
        """
        original = self.command
        files = ["./" + path if path.startswith("-") else path for path in files]
        kept, index, saw_path = [], 0, False
        while index < len(self.arguments):
            word = self.arguments[index]
            if word == "--":
                kept.append(word)
                break
            if word.startswith("-") and saw_path:
                return original
            if word in VALUE_OPTIONS:
                if index + 1 == len(self.arguments) or self.arguments[index + 1].startswith("-"):
                    return original
                kept.extend(self.arguments[index : index + 2])
                index += 2
                continue
            if word in FLAG_OPTIONS or ("=" in word and word.split("=", 1)[0] in VALUE_OPTIONS):
                kept.append(word)
            elif word.startswith("-"):
                return original
            else:
                saw_path = True
            index += 1
        return shlex.join([*self.prefix, self.node, *kept, *files])


def parse(command):
    """Keep one direct Node test invocation; shell wrappers remain unsupported."""
    found = _split_command(command)
    if not found:
        return None
    prefix, words = found
    return Invocation(words[0], tuple(words[1:]), command, tuple(prefix))


def exclude_tests(command, names):
    """Build one retry of a direct Node invocation using exact leaf names."""
    found = _split_command(command)
    if not found or not names:
        return None
    prefix, words = found
    if any(word.startswith("--test-skip-pattern") for word in words):
        return None
    if any(not name or any(ord(char) < 32 for char in name) for name in names):
        return None
    # JS and Python disagree about escaping ordinary punctuation. Quote only
    # the regex characters, and let shlex quote the full option for the shell.
    names = [re.sub(r"([.\^$*+?{}\[\]\\|()])", r"\\\1", name) for name in names]
    return shlex.join([*prefix, words[0], "--test-skip-pattern=^(?:" + "|".join(names) + ")$", *words[1:]])


def result_capture(receipt, report):
    """Retain the exact structured output used for a collateral recheck."""
    path = Path(report).absolute()
    if not path.is_symlink() and path.is_file() and path.stat().st_nlink == 1:
        receipt["node_capture"] = {"path": str(path), "sha256": util.file_hash(path)}


def _command_tokens(command: str) -> list[str]:
    words = shlex.split(command)
    if words[:4] == ["npm", "exec", "--silent", "--call"] and len(words) == 5:
        steps = npm_scripts.split_and(words[4])
        if steps:
            return [token for step in steps for token in shlex.split(step)]
    return words


def bound_results(receipt, root):
    """Re-read only the exact runner-reported capture retained by this check."""
    capture = receipt.get("node_capture") or {}
    try:
        path = Path(capture["path"])
        if (
            command_receipt.owned_relative(path, root) is None
            or path.stat().st_nlink != 1
            or not path.is_file()
            or f"--test-reporter-destination={path.resolve()}" not in _command_tokens(receipt["command"])
        ):
            return None
        captured = path.read_bytes()
        if hashlib.sha256(captured).hexdigest() != capture["sha256"]:
            return None
        return result_events(captured.decode())
    except (OSError, ValueError, KeyError, TypeError):
        return None


def script_steps(script):
    """(build steps, test invocation) for an npm ``test`` script of the form ``BUILD && node --test ...``.

    The project's own script names the steps its tests need first, such as compiling TypeScript the
    tests load (``tsc -p tsconfig.test.json && node --test out-test/test/*.test.js``). Running only the
    ``node --test`` part runs the tests against a missing or stale build. Returns None for any other
    script, including a plain ``node --test`` with nothing before it.
    """
    if not isinstance(script, str) or "\n" in script or "\r" in script:
        return None
    steps = [step.strip() for step in script.split(" && ")]
    if len(steps) < 2 or not all(steps):
        return None
    invocation = parse(steps[-1])
    return (" && ".join(steps[:-1]), invocation) if invocation else None


def build_first(setup, command, actual):
    """``actual`` (``command`` as the runner runs it) after the framework's build ``setup``, when ``command``
    is a direct ``node --test`` run; the whole suite (``npm test``) builds by itself. Without it a targeted
    run's tests load a missing or stale build."""
    return f"{setup} && {actual}" if setup and command_words(command) else actual


def build_command(steps):
    """The command that runs a test script's build steps as ``npm test`` would, with the package's
    ``node_modules/.bin`` on the path."""
    return "npm exec --call " + shlex.quote(steps)


def _reporter_options(result_path):
    reporter = Path(__file__).with_name("autocode_node_reporter.cjs").resolve()
    return [
        "--test-reporter=spec",
        "--test-reporter-destination=stdout",
        f"--test-reporter={reporter}",
        f"--test-reporter-destination={Path(result_path).resolve()}",
    ]


def _insert_after_runtime(command: str, inserted: list[str]) -> str:
    found = _split_command(command)
    if not found:
        return command
    prefix, words = found
    head_count = len(prefix) + 1
    parts = command.strip().split(" ", head_count)
    if len(parts) > head_count and parts[-1].strip():
        head = " ".join(parts[:head_count])
        try:
            plain = shlex.split(head) == [*prefix, words[0]]
        except ValueError:
            plain = False
        if plain:
            return " ".join([head, shlex.join(inserted), parts[-1].strip()])
    return shlex.join([*prefix, words[0], *inserted, *words[1:]])


def with_name_pattern(command: str, pattern: str) -> str:
    """Insert ``--test-name-pattern`` while keeping any unquoted path globs intact."""
    return _insert_after_runtime(command, ["--test-name-pattern", pattern])


def instrument(command, result_path, tree=None):
    del tree
    return _insert_after_runtime(command, _reporter_options(result_path))


def npm_test_declaration(command, tree):
    """Whether the command names a local npm test that can be resolved before execution."""
    found = npm_scripts.test_script(command, tree)
    if not found:
        return None
    scripts, extra, prefix = found
    script = scripts.get("test")
    if extra or prefix != "." or scripts.get("pretest") or scripts.get("posttest") or not isinstance(script, str):
        return None
    if os.path.lexists(os.path.join(tree, ".npmrc")):
        return None
    return script


def npm_test(command, tree):
    """What ``npm test`` runs in ``tree`` when its ``test`` script is node's own test runner: (the build
    steps before it or None, the ``node --test`` command as package.json writes it). None otherwise.

    The suite of such a project is ``npm test`` (autocode_toolchain_suite.detect), and node reads a
    reporter option only before the test paths, so one appended after ``npm test --`` is ignored. A
    change that touched no test file ran only that suite and had no per-test results: a refactor guarded
    by the project's existing tests stayed unproven and the person was asked (live run, 2026-11-13).
    The runner therefore runs the script's own command, as it already does for changed test files.

    None when npm would run more than that command, run it differently or run it elsewhere: a ``pretest``
    or ``posttest`` script, an ``.npmrc`` in the package (it can set the script's shell or node's options),
    words after ``--``, or a ``--prefix`` package.
    """
    script = npm_test_declaration(command, tree)
    if script is None:
        return None
    # Only a plain invocation is returned: behind an env prefix (either form) the runner's
    # reporter rewrite would land before the runtime, so npm runs it differently (#4599).
    invocation = parse(script)
    if invocation is not None and not invocation.prefix:
        return None, script.strip()
    steps = script_steps(script)
    return (steps[0], steps[1].command) if steps else None


def instrument_npm(command, result_path, tree):
    """The command that runs what ``npm test`` runs (``npm_test``) with the runner's reporter, or None.

    The script's text after the runtime is kept as written, so the shell expands a path pattern
    (``tests/*.test.js``) exactly as it does for ``npm test``."""
    found = npm_test(command, tree)
    if not found:
        return None
    build, script = found
    runtime, _, rest = script.partition(" ")
    try:
        plain = shlex.split(runtime) == command_words(script)[:1]
    except ValueError:
        plain = False
    actual = (
        " ".join([runtime, shlex.join(_reporter_options(result_path)), rest.strip()])
        if plain and rest.strip()
        else instrument(script, result_path)
    )
    return f"{build_command(build)} && {actual}" if build else actual


def test_files(root, paths):
    """Recognize node:test imports in candidate test files; never execute discovery code."""
    selected = []
    for name in paths:
        if PurePosixPath(name).suffix not in (".js", ".mjs", ".cjs", ".ts", ".mts", ".cts"):
            continue
        try:
            source = (Path(root) / name).read_text(errors="replace")
        except OSError:
            continue
        if re.search(r"(?:\bfrom\s*|\b(?:require|import)\s*\(\s*)['\"]node:test['\"]", source):
            selected.append(name)
    return sorted(selected)


def results(path):
    """Return complete per-test results, or None for absent/invalid/ambiguous evidence."""
    try:
        return result_events(Path(path).read_text())
    except (OSError, ValueError):
        return None


def result_events(text):
    try:
        rows = [json.loads(line) for line in text.splitlines()]
        if len(rows) < 3 or rows[0] != {"protocol": "autocode-node-tests", "version": 1} or rows[-1] != {"type": "end"}:
            return None
        open_starts: dict[tuple, list[str]] = {}
        parents: dict[tuple[str, int], tuple[str, ...]] = {}
        active_parents: dict[int, tuple[str, ...]] = {}
        summary = None
        counts = dict(tests=0, suites=0, passed=0, failed=0, skipped=0, todo=0, cancelled=0)
        passed, failed, skipped, collection = set(), set(), set(), set()
        uncollected, cancelled_by_parent = set(), set()
        for row in rows[1:-1]:
            if not isinstance(row, dict) or summary is not None:
                return None
            kind = row["type"]
            if kind == "summary":
                if not isinstance(row.get("counts"), dict):
                    return None
                summary = row
                continue
            file, name, depth = row["file"], row["name"], row["nesting"]
            if (
                not isinstance(file, str)
                or not file
                or PurePosixPath(file).is_absolute()
                or ".." in PurePosixPath(file).parts
                or not isinstance(name, str)
                or not name
                or type(depth) is not int
                or depth < 0
            ):
                return None
            key = (file, name, depth, row["line"], row["column"])
            if kind == "start":
                for deeper in [seen_depth for seen_depth in active_parents if seen_depth >= depth]:
                    del active_parents[deeper]
                parent = (parents.get((file, depth - 1)) or active_parents.get(depth - 1) or ()) if depth else ()
                if depth and not parent:
                    return None
                names = (*parent, name)
                # Tests of one name in one file are one identity (autocode_repeated_tests).
                identity = file + "::" + "::".join(names)
                open_starts.setdefault(key, []).append(identity)
                parents[file, depth] = names
                active_parents[depth] = names
                continue
            if kind not in ("pass", "fail") or not open_starts.get(key):
                return None
            identity = open_starts[key].pop(0)
            if not open_starts[key]:
                del open_starts[key]
            if row["test_type"] == "suite":
                counts["suites"] += 1
                continue
            if row["test_type"] != "test":
                return None
            counts["tests"] += 1
            category = (
                "skipped"
                if row.get("skip")
                else "todo"
                if row.get("todo")
                else "cancelled"
                if row.get("failure_type") in ("cancelledByParent", "testAborted", "testTimeoutFailure")
                else "passed"
                if kind == "pass"
                else "failed"
            )
            counts[category] += 1
            # Node reports an empty file as one passing test, or an import failure as one
            # failing test. Neither executed a named case, even if the file has its name.
            if row.get("file_wrapper"):
                if kind == "fail":
                    failed.add(file + "::[collection]")
                    collection.add(file + "::[collection]")
                    uncollected.add(file + "::[collection]")
            elif category in ("skipped", "todo"):
                skipped.add(identity)
            elif category == "passed":
                passed.add(identity)
            else:
                failed.add(identity)
                if row.get("failure_type") == "cancelledByParent":
                    cancelled_by_parent.add(identity)
                if row.get("failure_type") != "testCodeFailure":
                    collection.add(identity)  # a failed hook/cancellation is not a reproduction
        if (
            summary is None
            or open_starts
            or any(
                type(summary["counts"].get(key)) is not int or summary["counts"][key] != value
                for key, value in counts.items()
            )
        ):
            return None
        states: dict[str, set[str]] = {}
        for state, found in (("passed", passed), ("failed", failed), ("skipped", skipped)):
            for identity in found:
                states.setdefault(identity, set()).add(state)
        settled = repeated_tests.settle(states)
        passed, failed, skipped = settled["passed"], settled["failed"], settled["skipped"]
        return {
            "passed": sorted(passed),
            "failed": sorted(failed),
            "skipped": sorted(skipped),
            "collection_errors": sorted(collection),
            "uncollected": sorted(uncollected),
            "total": len(passed | failed | skipped),
            "complete": True,
            **({"cancelled_by_parent": sorted(cancelled_by_parent)} if cancelled_by_parent else {}),
        }
    except (OSError, ValueError, KeyError, TypeError):
        return None
