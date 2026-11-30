"""Replay a merged upstream bug fix as a scenario, and score deliveries against the maintainer's own fix.

    python3 scenarios/oss_replay.py add --git https://github.com/go-chi/chi.git --commit FIX_SHA \\
        --id bugfix-realrepo-chi-tee-byte-count --title "..." --brief brief.txt --test "go test ./..."
    python3 scenarios/oss_replay.py score OUT [--markdown OUT/SCORECARD.md]

``add`` turns one upstream fix commit (a squash commit, or a pull request's merge commit) into a catalog
entry (scenarios/README.md, "Replaying upstream fixes"). It reads only Git: the seed is the fix commit's
first parent, pinned in ``[seed]``; the maintainer's test files at the fix commit become ``hidden/`` (the
holdout the oracle lays over a delivery); every file the fix changed becomes ``reference/``; the test files
alone become ``broken/tests-only/``. The brief is written by a person from the bug report, never generated
from the fix, and ``add`` refuses one that names an identifier the fix introduced.

``score`` reads every result under an evidence directory (``run``, ``compare`` or a batch) and prints one
row per delivery: whether the maintainer's tests passed, the delivered implementation's size against the
maintainer's (changed lines in non-test source files), how many of the maintainer's files it touched, where
the run stopped, its cost and its time.

Black box: like the rest of scenarios/, this never imports AutoCode.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from harness.oracle import is_code_path, is_test_path  # noqa: E402

CATALOG = HERE / "catalog"
CACHE = HERE.parent / ".scenario-runs" / "oss-replay"


def git(*args: str, cwd: Path | None = None, check: bool = True) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and proc.returncode:
        raise SystemExit(f"git {' '.join(args)}: {proc.stderr.strip()}")
    return proc.stdout


def git_bytes(*args: str, cwd: Path) -> bytes:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, check=True).stdout


def fetch(url: str, commit: str, cache: Path) -> Path:
    """A blobless bare clone of ``url`` that holds ``commit``, kept under ``cache`` between calls."""
    name = re.sub(r"[^A-Za-z0-9_.-]+", "_", url.removesuffix(".git").split("://", 1)[-1])
    repo = cache / f"{name}.git"
    if not repo.is_dir():
        cache.mkdir(parents=True, exist_ok=True)
        git("clone", "--quiet", "--bare", "--filter=blob:none", url, str(repo))
    if git("cat-file", "-t", commit, cwd=repo, check=False).strip() != "commit":
        git("fetch", "--quiet", "origin", commit, cwd=repo)
    return repo


def added_identifiers(repo: Path, parent: str, commit: str, paths: list[str]) -> set[str]:
    """Code names on the fix's added lines in ``paths`` that the parent's version of those files never used.

    A code name is snake_case or camelCase outside a comment: plain words in comments and docstrings are how
    a bug report reads too, so they say nothing about the fix."""
    words = re.compile(r"[A-Za-z_][A-Za-z0-9_]{3,}")
    comment = re.compile(r"(//|#).*$")

    def names(text: str) -> set[str]:
        found = set(words.findall("\n".join(comment.sub("", line) for line in text.splitlines())))
        return {word for word in found if "_" in word.strip("_") or re.search(r"[a-z][A-Z]", word)}

    new: set[str] = set()
    for path in paths:
        before = git("show", f"{parent}:{path}", cwd=repo, check=False)
        diff = git("diff", parent, commit, "--", path, cwd=repo)
        added = "\n".join(line[1:] for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++"))
        new |= names(added) - set(words.findall(before))
    return new


def default_holdout(test: str, test_files: list[str], added_tests: list[str]) -> str:
    """The maintainer's tests only: their Go packages (the tests the fix added, by name), or their pytest files."""
    if test.strip().startswith("go test"):
        folders = sorted({str(PurePosixPath(path).parent) for path in test_files})
        packages = ["." if folder == "." else f"./{folder}" for folder in folders]
        run = f" -run '^({'|'.join(added_tests)})$'" if added_tests else ""
        return f"go test {' '.join(packages)}{run}"
    if "pytest" in test:
        return f"{test} {' '.join(test_files)}"
    raise SystemExit("cannot derive the holdout command from --test; pass --holdout")


ORACLE = '''"""{title}

A replayed upstream fix (scenarios/oss_replay.py): {url}
at {commit}{pr}.

The seed is that commit's first parent; hidden/ holds the maintainer's test files at the fix, laid over the
delivery at their own paths. The checks are replay_checks': the project's suite passes as delivered, the
maintainer's tests pass, and no test file of the seed was deleted.
"""

from harness.oracle import replay_checks

UPSTREAM = "{url}"
FIX_COMMIT = "{commit}"
TEST = {test!r}
HOLDOUT = {holdout!r}
TIMEOUT = {timeout}


def check(project, scenario, run=None):
    return replay_checks(project, scenario, test=TEST, holdout=HOLDOUT, timeout=TIMEOUT)
'''


def cmd_add(args) -> int:
    target = CATALOG / args.id
    if target.exists():
        raise SystemExit(f"{target} exists; pick another --id or remove it first")
    if not args.id.startswith("bugfix-realrepo-"):
        raise SystemExit("a replayed fix is a pinned real repository: its id starts with bugfix-realrepo-")
    brief = Path(args.brief).read_text().strip()
    repo = fetch(args.git, args.commit, Path(args.cache))
    commit = git("rev-parse", f"{args.commit}^{{commit}}", cwd=repo).strip()
    parent = git("rev-parse", f"{commit}^1", cwd=repo).strip()
    changes = [
        line.split("\t") for line in git("diff", "--name-status", "--no-renames", parent, commit, cwd=repo).splitlines()
    ]
    deleted = [path for status, path in changes if status == "D"]
    if deleted:
        raise SystemExit(f"the fix deletes {deleted}; a reference laid over the seed cannot delete a file")
    paths = [path for _, path in changes]
    tests = [path for path in paths if is_test_path(path)]
    code = [path for path in paths if is_code_path(path)]
    if not tests:
        raise SystemExit("the fix changes no test file, so there is no maintainer test to hold out")
    if not code:
        raise SystemExit("the fix changes no source file outside the tests; nothing to replay")
    introduced = added_identifiers(repo, parent, commit, code) - set(args.allow_hint)
    hints = sorted(name for name in introduced if re.search(rf"\b{name}\b", brief))
    if hints:
        raise SystemExit(
            f"the brief names {hints}, which the fix introduced; describe the bug, not its fix "
            "(--allow-hint NAME for a name the bug report itself uses)"
        )
    test_diff = git("diff", parent, commit, "--", *tests, cwd=repo)
    added_tests = re.findall(r"^\+func (Test\w+)\(", test_diff, flags=re.M)
    holdout = args.holdout or default_holdout(args.test, tests, added_tests)
    for folder, selected in (("hidden", tests), ("reference", paths), ("broken/tests-only", tests)):
        for path in selected:
            destination = target / folder / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(git_bytes("show", f"{commit}:{path}", cwd=repo))
    (target / "brief.md").write_text(brief + "\n")
    requires = f"requires = {json.dumps(args.requires)}\n" if args.requires else ""
    pr = f" (pull request #{args.pr})" if args.pr else ""
    (target / "scenario.toml").write_text(
        f"title = {json.dumps(args.title)}\n"
        'category = "bugfix"\n'
        f"{requires}"
        f"# Replayed upstream fix: {args.git} {commit}{pr}. Maintainer's change: {', '.join(paths)}.\n"
        "# hidden/ and broken/tests-only/ are its test files; reference/ is every file it changed\n"
        "# (scenarios/oss_replay.py).\n"
        "\n[seed]\n"
        f'git = "{args.git}"\n'
        f'commit = "{parent}"\n'
        "\n[run]\n"
        f"timeout_minutes = {args.timeout_minutes}\n"
        "\n[fake]\n"
        f"check = {json.dumps(args.test)}\n"
    )
    (target / "oracle.py").write_text(
        ORACLE.format(
            title=args.title,
            url=args.git,
            commit=commit,
            pr=pr,
            test=args.test,
            holdout=holdout,
            timeout=args.oracle_timeout,
        )
    )
    print(f"{target}: seed {parent[:12]}, {len(tests)} hidden test file(s), holdout `{holdout}`")
    print(f"check it: python3 scenarios/run.py check {args.id}")
    return 0


# --- score -----------------------------------------------------------------------------------------------


def numstat(project: Path, base: str | None = None) -> dict[str, int]:
    """Changed lines per path in a delivered project since its seed commit, untracked files included."""
    if base is None:
        roots = git("rev-list", "--max-parents=0", "HEAD", cwd=project, check=False).split()
        if not roots:
            return {}
        base = roots[-1]
    changed: dict[str, int] = {}
    for line in git("diff", "--numstat", "--no-renames", base, "--", cwd=project, check=False).splitlines():
        added, removed, path = line.split("\t", 2)
        if added != "-":
            changed[path] = int(added) + int(removed)
    for path in git("ls-files", "--others", "--exclude-standard", cwd=project, check=False).splitlines():
        try:
            changed[path] = len((project / path).read_text(errors="replace").splitlines())
        except OSError:
            continue
    return {path: count for path, count in changed.items() if not path.startswith(".autocode/")}


def reference_numstat(scenario_dir: Path, seed: Path) -> dict[str, int]:
    """Changed lines per path of the maintainer's fix: reference/ against the seed."""
    reference = scenario_dir / "reference"
    changed = {}
    for path in sorted(p for p in reference.rglob("*") if p.is_file()):
        relative = path.relative_to(reference).as_posix()
        before = seed / relative
        out = subprocess.run(
            ["git", "diff", "--no-index", "--numstat", str(before) if before.is_file() else "/dev/null", str(path)],
            capture_output=True,
            text=True,
        ).stdout.split("\t")
        if len(out) >= 2 and out[0] != "-":
            changed[relative] = int(out[0]) + int(out[1])
    return changed


def implementation(changed: dict[str, int]) -> dict[str, int]:
    return {path: count for path, count in changed.items() if is_code_path(path)}


def claude_cost(log: Path) -> float | None:
    """``total_cost_usd`` from a ``claude -p --output-format json`` baseline's saved stdout."""
    try:
        text = log.read_text(errors="replace")
    except OSError:
        return None
    match = re.search(r'"total_cost_usd"\s*:\s*([0-9.]+)', text)
    return float(match.group(1)) if match else None


def arm_of(result: dict, directory: Path) -> str:
    if directory.name.endswith("-baseline"):
        return "baseline"
    return str(result.get("mode") or "autocode")


def row(result_path: Path) -> dict | None:
    from harness import catalog  # noqa: PLC0415 - loads every oracle's helpers only when scoring

    directory = result_path.parent
    result = json.loads(result_path.read_text())
    project = directory / "project"
    scenario_id = result.get("scenario")
    if not scenario_id or not project.is_dir() or not (CATALOG / scenario_id / "reference").is_dir():
        return None
    scenario = catalog.load(scenario_id)
    checks = {check["name"]: check["ok"] for check in result.get("checks") or []}
    delivered = implementation(numstat(project))
    maintainer = implementation(reference_numstat(scenario.dir, scenario.seed))
    delivered_lines, maintainer_lines = sum(delivered.values()), sum(maintainer.values())
    baseline = directory.name.endswith("-baseline")
    cost = (
        claude_cost(Path(result.get("log") or directory / "agent.log"))
        if baseline
        else ((result.get("cost") or {}).get("spent_usd"))
    )
    status = result.get("status") if baseline else result.get("runner_status")
    return {
        "scenario": scenario_id,
        "arm": arm_of(result, directory),
        "verdict": result.get("verdict"),
        "holdout_pass": checks.get("hidden_tests_pass"),
        "suite_pass": checks.get("project_tests_pass"),
        "claimed": status in ("COMPLETE", "TASK_COMPLETE"),
        "status": status or result.get("harness_error"),
        "impl_lines": delivered_lines,
        "maintainer_lines": maintainer_lines,
        "size_ratio": round(delivered_lines / maintainer_lines, 2) if maintainer_lines else None,
        "files_overlap": f"{len(set(delivered) & set(maintainer))}/{len(maintainer)}",
        "extra_files": sorted(set(delivered) - set(maintainer)),
        "cost_usd": cost,
        "seconds": result.get("wall_seconds") or result.get("seconds"),
        "evidence": str(directory),
    }


def markdown(rows: list[dict]) -> str:
    def cell(value):
        return "" if value is None else ("yes" if value is True else "no" if value is False else str(value))

    lines = [
        "| Case | Arm | Holdout | Suite | Claimed done | Stop | Impl lines (maintainer) | Ratio | Files | Cost $ | Min |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in rows:
        minutes = round(r["seconds"] / 60, 1) if r["seconds"] else None
        cost = round(r["cost_usd"], 2) if isinstance(r["cost_usd"], (int, float)) else None
        stop = "" if r["claimed"] else cell(r["status"])
        lines.append(
            f"| {r['scenario'].removeprefix('bugfix-realrepo-')} | {r['arm']} | {cell(r['holdout_pass'])} | "
            f"{cell(r['suite_pass'])} | {cell(r['claimed'])} | {stop} | {r['impl_lines']} ({r['maintainer_lines']}) | "
            f"{cell(r['size_ratio'])} | {r['files_overlap']} | {cell(cost)} | {cell(minutes)} |"
        )
    lines.append("")
    for arm in sorted({r["arm"] for r in rows}):
        mine = [r for r in rows if r["arm"] == arm]
        passed = sum(1 for r in mine if r["holdout_pass"])
        ratios = sorted(r["size_ratio"] for r in mine if r["size_ratio"] is not None and r["holdout_pass"])
        median = ratios[len(ratios) // 2] if ratios else None
        spent = sum(r["cost_usd"] for r in mine if isinstance(r["cost_usd"], (int, float)))
        lines.append(
            f"- **{arm}**: maintainer's tests pass {passed}/{len(mine)}; stopped without claiming done "
            f"{sum(1 for r in mine if not r['claimed'])}; median size ratio of passing deliveries "
            f"{cell(median)}; reported cost ${spent:.2f}"
        )
    return "\n".join(lines) + "\n"


def cmd_score(args) -> int:
    rows = [r for path in sorted(Path(args.out).rglob("result.json")) if (r := row(path))]
    rows.sort(key=lambda r: (r["scenario"], r["arm"]))
    if not rows:
        print(f"no replayed-fix results under {args.out}")
        return 1
    text = markdown(rows)
    print(text)
    target = Path(args.markdown) if args.markdown else Path(args.out) / "SCORECARD.md"
    target.write_text(text)
    target.with_suffix(".json").write_text(json.dumps(rows, indent=2))
    print(f"written: {target}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add", help="make a catalog entry from one upstream fix commit")
    add.add_argument("--git", required=True, help="the upstream repository's clone URL")
    add.add_argument("--commit", required=True, help="the fix: a squash commit or a pull request's merge commit")
    add.add_argument("--id", required=True, help="the catalog id, bugfix-realrepo-<name>")
    add.add_argument("--title", required=True)
    add.add_argument("--brief", required=True, help="a file with the bug as a user reports it, without the fix")
    add.add_argument("--test", required=True, help="the project's own test command, run from its root")
    add.add_argument("--holdout", help="the command that runs the maintainer's tests (derived for go test and pytest)")
    add.add_argument("--requires", action="append", default=[], help="a tool the case needs on PATH, e.g. go")
    add.add_argument("--pr", help="the upstream pull request number, for the record")
    add.add_argument("--allow-hint", action="append", default=[], help="an introduced name the bug report itself uses")
    add.add_argument("--timeout-minutes", type=int, default=60)
    add.add_argument("--oracle-timeout", type=int, default=600, help="seconds for each oracle test command")
    add.add_argument("--cache", default=str(CACHE), help="where upstream clones are kept")
    add.set_defaults(func=cmd_add)
    score = sub.add_parser("score", help="scorecard of the replayed-fix deliveries under an evidence directory")
    score.add_argument("out")
    score.add_argument("--markdown", help="where to write the scorecard (default OUT/SCORECARD.md)")
    score.set_defaults(func=cmd_score)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
