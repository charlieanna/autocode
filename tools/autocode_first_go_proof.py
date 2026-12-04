"""Bind the existing first-Go-project exception to its actual no-suite and test runs."""

import json
import os
import re
import shlex
import stat
import subprocess
from pathlib import Path, PurePosixPath

try:
    from . import autocode_changed_code_measurement as measurement
    from . import autocode_command_receipt as command_receipt
    from . import autocode_diff_coverage as diff_coverage
    from . import autocode_first_suite as first_suite
    from . import autocode_go_tests as go_tests
    from . import autocode_package_scope as package_scope
    from . import autocode_util as util
    from . import autocode_verification_recovery as recovery
    from . import autocode_verification_schedule as schedule
except ImportError:
    import autocode_changed_code_measurement as measurement
    import autocode_command_receipt as command_receipt
    import autocode_diff_coverage as diff_coverage
    import autocode_first_suite as first_suite
    import autocode_go_tests as go_tests
    import autocode_package_scope as package_scope
    import autocode_util as util
    import autocode_verification_recovery as recovery
    import autocode_verification_schedule as schedule


def inputs_safe(tree, supply, *, expected_files=None):
    """Refuse unrecorded ignored inputs and any extra copied or linked dependencies."""
    if not isinstance(tree, (str, Path)):
        return False
    if supply is None:
        if expected_files is None:
            return False
    elif (
        getattr(supply, "recorded", None) is not True
        or getattr(supply, "unverified", None) != []
        or getattr(supply, "generated", None) != {}
        or getattr(supply, "vendored", None) != {}
    ):
        return False

    def raise_walk_error(error):
        raise error

    expected_dirs = (
        {
            parent.as_posix()
            for item in expected_files
            for parent in PurePosixPath(item).parents
            if parent.as_posix() != "."
        }
        if expected_files is not None
        else set()
    )
    try:
        tree = Path(tree)
        if tree.is_symlink() or not tree.is_dir():
            return False
        for directory, dirs, files in os.walk(tree, followlinks=False, onerror=raise_walk_error):
            folder = Path(directory)
            for name in (*dirs, *files):
                path = folder / name
                mode = path.lstat().st_mode
                if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                    return False
                relative = path.relative_to(tree).as_posix()
                if name in ("node_modules", ".venv", "venv") or (
                    name == "vendor" and not (stat.S_ISDIR(mode) and relative in expected_dirs)
                ):
                    return False
                if (
                    stat.S_ISREG(mode)
                    and expected_files is not None
                    and relative != ".git"
                    and relative not in expected_files
                ):
                    return False
        return True
    except OSError:
        return False


def _command(framework, command):
    package, inner = package_scope.split(framework, command)
    parsed = go_tests.parse(inner)
    if parsed is None:
        return None
    result = parsed.instrument()
    return package_scope.command(package, result) if package else result


def _only_no_project_output(text, *, package=None):
    """Reject an unrelated tool failure even when it quotes a no-project phrase."""
    if first_suite.missing_package_dir_output(text, package):
        return True
    marker = False
    for raw in text.splitlines():
        if not raw.strip():
            continue
        line = raw
        if raw.startswith("{"):
            try:
                event = json.loads(raw)
            except ValueError:
                return False
            if (
                not isinstance(event, dict)
                or event.get("Action") not in ("build-output", "build-fail", "start", "output", "fail")
                or event.get("Test")
                or event.get("Package", "") not in ("", ".", "./...")
                or event.get("ImportPath", "") not in ("", ".", "./...")
                or event.get("FailedBuild", "") not in ("", ".", "./...")
            ):
                return False
            line = str(event.get("Output") or "").strip()
            if not line:
                continue
        line = line.strip()
        if (
            line in ('go: warning: "./..." matched no packages', "no packages to test")
            or line
            in (
                "go: go.mod file not found in current directory or any parent directory; see 'go help modules'",
                "go: cannot find main module; see 'go help modules'",
            )
            or re.fullmatch(
                r"pattern \./\.\.\.: directory prefix .* does not contain main module(?: or its selected dependencies)?",
                line,
            )
        ):
            marker = True
        elif line not in ("# ./...", "FAIL", "FAIL\t./... [setup failed]", "FAIL\t./... [build failed]"):
            return False
    return marker


def _capture(receipt, expected, root):
    if (
        not isinstance(receipt, dict)
        or set(command_receipt.OWNERSHIP_FIELDS) - set(receipt)
        or receipt.get("command") != expected
        or receipt.get("output_truncated")
        or not schedule.intact(receipt, root=root)
    ):
        return None
    try:
        execution_root = Path(receipt["execution_root"])
        scratch_root = execution_root.parent
        if scratch_root.name != "scratch":
            return None
        owned = command_receipt.owned_relative(receipt["output"], root)
        if owned is None:
            return None
        recorded = owned[0] / owned[1]
        bound = recovery.bind_command(
            recorded.parent,
            {**receipt, "output": str(recorded), "processes": []},
            preparation_cwd=execution_root,
            scratch_root=scratch_root,
        )
        if (
            bound["pins"].get(receipt["supervision"]["receipt"]) != receipt["supervision_sha256"]
            or bound["output_sha256"] != receipt["output_sha256"]
        ):
            return None
        data = measurement.pinned(receipt.get("output"), receipt.get("output_sha256"), root)
        text = data.decode("utf-8", "replace")
        if receipt.get("tail") != data[-4000:].decode("utf-8", "replace"):
            return None
        observed = go_tests.results(text)
        if observed != receipt.get("results"):
            return None
        return {**receipt, "tail": text[-4000:], "results": observed}, text
    except (OSError, TypeError, ValueError, KeyError, recovery.receipts.OwnershipUncertain):
        return None


def _started_passes(text, passed):
    """Each credited named pass must have an earlier native run event."""
    started, observed = set(), set()
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, TypeError):
            continue
        if not isinstance(event, dict) or not event.get("Test"):
            continue
        key = f"{event.get('Package') or ''}::{event['Test']}"
        if event.get("Action") == "run":
            started.add(key)
        elif event.get("Action") == "pass":
            if key not in started:
                return False
            observed.add(key)
            started.remove(key)
    return bool(passed) and set(passed) <= observed


def absent(base_suite, base, suite_command, candidate, regression_command, framework, root, *, no_go_project):
    """Require both exact captured Go runs and the pinned inventory's no-project fact.

    This authorizes only the already-approved first-Go-project comparison, not a
    source-read boundary or any observation from a targeted original-code run.
    """
    if (
        no_go_project is not True
        or not base
        or not isinstance(base_suite, dict)
        or base_suite.get("base") != base
        or base_suite.get("command") != suite_command
        or getattr(framework, "name", None) != "go"
    ):
        return False
    before_command = _command(framework, suite_command)
    after_command = _command(framework, regression_command)
    if before_command is None or after_command is None:
        return False
    before = _capture(base_suite.get("receipt"), before_command, root)
    after = _capture(candidate, after_command, root)
    package = getattr(framework, "directory", None)
    return bool(
        before
        and after
        and _only_no_project_output(before[1], package=package)
        and first_suite.absent_go_suite(before[0], after[0], no_go_project=True)
        and _started_passes(after[1], after[0]["results"]["passed"])
    )


def _prepared_inputs(run, tree, test_changes):
    if tree is None or (run.ignored_inputs is None and run.generated_unrecorded):
        return False
    # Compare the prepared tree to its base index and the two overlays the verification
    # owner supplied; when ignored_inputs is present, also verify its supply record.
    try:
        indexed = set(util.git_names(util.source_git(tree, "ls-files", "-z", timeout=15)))
    except (OSError, ValueError, subprocess.TimeoutExpired, util.Paused):
        return inputs_safe(tree, run.ignored_inputs) if run.ignored_inputs is not None else False
    prerequisites = (run.proof.get("test_prerequisites") or {}).get("files", {})
    overlays = {name for name, status in test_changes.items() if status != "deleted"}
    return inputs_safe(tree, run.ignored_inputs, expected_files=indexed | overlays | prerequisites.keys())


def covered_filter(first_go_proved, run, trees, execute, diff_text):
    if not first_go_proved:
        return None
    return lambda names: covered_tests(names, run, trees, execute, diff_text)


def covered_tests(names, run, trees, execute, diff_text):
    """Subset of ``names`` that execute at least one changed product line on a multi-test first-Go run."""
    coverage = run.proof.get("diff_coverage")
    if len(names) <= 1 or not isinstance(coverage, dict) or not coverage.get("collected") or coverage.get("unmeasured"):
        return None
    measured = coverage.get("measured_lines") or {}
    if not any(isinstance(r, dict) and r.get("executed") for r in measured.values()):
        return []
    if len(names) > 20:
        return list(names)
    text = diff_text()
    if not text:
        return list(names)
    tree = Path(trees["candidate"])
    package = getattr(run.framework, "directory", None)
    mod_root = tree / package if package else tree
    module = diff_coverage.go_module(mod_root)
    evidence = Path(run.run_dir) / "diff-coverage" / "per-test"
    evidence.mkdir(parents=True, exist_ok=True)
    kept = []
    for index, item in enumerate(names):
        pkg, sep, func = item.partition("::")
        if not sep or not func:
            kept.append(item)
            continue
        target = (
            "."
            if module and pkg == module
            else f"./{pkg[len(module) + 1 :]}"
            if module and pkg.startswith(module + "/")
            else "./..."
        )
        report = (evidence / f"cover-{index}.out").resolve()
        report.unlink(missing_ok=True)
        inner = f"go test -coverprofile={shlex.quote(str(report))} -run {shlex.quote('^' + re.escape(func) + '$')} {shlex.quote(target)}"
        cmd = package_scope.command(package, inner) if package else inner
        execute(cmd, evidence / f"run-{index}.log")
        single = diff_coverage.finish("go coverprofile", report, tree, text)
        single_measured = single.get("measured_lines") or {}
        if not single.get("collected") or any(
            isinstance(r, dict) and r.get("executed") for r in single_measured.values()
        ):
            kept.append(item)
    return kept


def qualify(run, trees, candidate, no_go_project, test_changes):
    """Hold, never execute the contaminated base, when first-Go evidence is unavailable."""
    framework = run.framework
    first_go = bool(no_go_project and run.new_behavior and not run.preserve and framework and framework.name == "go")
    if not first_go:
        return False, False
    proved = _prepared_inputs(run, trees.get("base_with_tests"), test_changes) and absent(
        run.base_suite,
        run.base,
        run.commands["suite"],
        candidate,
        run.commands["regression"],
        framework,
        Path(run.run_dir).parent,
        no_go_project=True,
    )
    if not proved:
        run.unverified.append("The first Go project's pinned no-project baseline or candidate check is unavailable")
    return True, proved
