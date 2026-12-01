"""Historical OSS PR Replay & Maintainer-Diff Harness integrated with AutoCode Arena.

Automates Offline Historical Bug Replay safely across the 10 curated Go and Python
repositories (or any public GitHub repository):
  1. Fetches merged bug-fix PR metadata (preferring linked bug-report issues so
     prompts describe the symptom rather than the maintainer's fix).
  2. Extracts leak-free frozen trees (git archive, never exposing MERGE_SHA or
     FETCH_HEAD in a shared .git worktree).
  3. Splits PARENT_SHA..MERGE_SHA into hidden Holdout Regression Tests vs.
     Maintainer Implementation Diff.
  4. Generates a hermetic, non-mutating holdout oracle and ingests the case into
     AutoCode Arena (verifying FAIL on PARENT_SHA and PASS on MERGE_SHA).
  5. Runs Single-Model vs. AutoCode arms and emits side-by-side Bloat Ratio,
     File-Overlap, Holdout Pass@1, and Silent-Escape scorecards.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

import autocode_arena_policy as policy  # noqa: E402

ARENA_CLI = ROOT / "tools" / "autocode_arena.py"
DEFAULT_CACHE = Path(os.environ.get("WORK_ROOT", Path.home() / ".cache" / "autocode-oss-bench"))


@dataclass(frozen=True)
class RepoSpec:
    slug: str
    language: str
    test_cmd: str
    python_deps: tuple[str, ...] = ()
    dist_name: str | None = None


CURATED_REPOS: dict[str, RepoSpec] = {
    "go-chi/chi": RepoSpec("go-chi/chi", "go", "go test -race ./..."),
    "spf13/cobra": RepoSpec("spf13/cobra", "go", "go test -race ./..."),
    "prometheus/client_golang": RepoSpec(
        "prometheus/client_golang",
        "go",
        "go test -skip 'TestGoCollector_ExposedMetrics|TestExpectedRuntimeMetrics' ./prometheus",
    ),
    "cli/cli": RepoSpec("cli/cli", "go", "go test ./pkg/cmd/... ./pkg/iostreams/..."),
    "sqlc-dev/sqlc": RepoSpec("sqlc-dev/sqlc", "go", "go test ./internal/migrations/... ./internal/compiler/..."),
    "jd/tenacity": RepoSpec(
        "jd/tenacity",
        "python",
        "python -m pytest",
        ("pytest", "coverage", "typeguard", "tornado"),
        "tenacity",
    ),
    "pallets/click": RepoSpec(
        "pallets/click",
        "python",
        "python -m pytest",
        ("pytest", "coverage"),
        "click",
    ),
    "python-attrs/attrs": RepoSpec(
        "python-attrs/attrs",
        "python",
        "python -m pytest",
        ("pytest", "coverage", "hypothesis", "cloudpickle", "zope.interface"),
        "attrs",
    ),
    "encode/httpx": RepoSpec(
        "encode/httpx",
        "python",
        "python -m pytest -o filterwarnings=default --ignore=tests/test_utils.py --ignore=tests/test_main.py",
        (
            "pytest",
            "coverage",
            "anyio",
            "trio",
            "uvicorn",
            "h2",
            "rich",
            "click",
            "trustme",
            "socksio",
            "httpcore",
            "certifi",
            "idna",
            "chardet==5.2.0",
            "brotli",
            "zstandard",
        ),
        "httpx",
    ),
    "Textualize/rich": RepoSpec(
        "Textualize/rich",
        "python",
        "python -m pytest tests",
        ("pytest", "coverage", "pygments==2.19.2", "markdown-it-py", "attrs"),
        "rich",
    ),
}

_CLOSING_ISSUE_RE = re.compile(
    r"(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+(?:([\w.-]+/[\w.-]+)?#(\d+)|https://github\.com/([\w.-]+/[\w.-]+)/issues/(\d+))",
    re.I,
)


class ReplayError(RuntimeError):
    """Actionable failure during OSS PR discovery, ingestion, or execution."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _run(cmd: list[str], *, cwd: Path | None = None, env: dict | None = None, timeout: int = 300) -> str:
    proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise ReplayError(f"Command failed ({' '.join(cmd[:4])}...): {detail}")
    return proc.stdout


def default_case_id(repo_slug: str, pr_number: int) -> str:
    repo_part = repo_slug.split("/")[-1].lower().replace("_", "-")
    return f"{repo_part}-pr-{pr_number}"


def fetch_pr_metadata(repo_slug: str, pr_number: int) -> dict:
    out = _run(
        [
            "gh",
            "pr",
            "view",
            str(pr_number),
            "--repo",
            repo_slug,
            "--json",
            "number,title,body,mergeCommit,baseRefOid,url,closingIssuesReferences",
        ]
    )
    data = json.loads(out)
    merge_oid = (data.get("mergeCommit") or {}).get("oid")
    if not merge_oid:
        raise ReplayError(f"PR {repo_slug}#{pr_number} has no mergeCommit (unmerged or missing).")
    return data


def _find_linked_issue_number(repo_slug: str, pr_data: dict) -> int | None:
    refs = pr_data.get("closingIssuesReferences") or []
    for ref in refs:
        if isinstance(ref, dict) and isinstance(ref.get("number"), int):
            repo_info = ref.get("repository") or {}
            name_with_owner = repo_info.get("nameWithOwner")
            if not name_with_owner or name_with_owner.lower() == repo_slug.lower():
                return int(ref["number"])
    for text in (pr_data.get("body") or "", pr_data.get("title") or ""):
        for match in _CLOSING_ISSUE_RE.finditer(text):
            explicit_repo = match.group(1) or match.group(3)
            num_str = match.group(2) or match.group(4)
            if explicit_repo and explicit_repo.lower() != repo_slug.lower():
                continue
            if num_str:
                return int(num_str)
    return None


def fetch_issue_metadata(repo_slug: str, issue_number: int) -> dict | None:
    try:
        out = _run(
            [
                "gh",
                "issue",
                "view",
                str(issue_number),
                "--repo",
                repo_slug,
                "--json",
                "number,title,body,url",
            ]
        )
        return json.loads(out)
    except (ReplayError, json.JSONDecodeError):
        return None


def sanitize_pr_body(body: str) -> str:
    """Strip common PR checklist boilerplate when no linked bug-report issue exists."""
    cleaned_lines: list[str] = []
    for line in (body or "").splitlines():
        if re.match(r"^\s*-\s*\[[ xX]\]\s+", line):
            continue
        cleaned_lines.append(line)
    return "\n".join(cleaned_lines).strip()


def build_problem_brief(repo_slug: str, pr_data: dict, *, issue_override: dict | None = None) -> tuple[dict, str]:
    """Return (issue_json_payload, provenance_source) preferring the pre-fix bug issue."""
    if issue_override is not None:
        return (
            {
                "title": str(issue_override.get("title") or pr_data["title"]).strip(),
                "body": str(issue_override.get("body") or "").strip(),
            },
            f"issue:{issue_override.get('number', 'custom')}",
        )
    linked_num = _find_linked_issue_number(repo_slug, pr_data)
    if linked_num is not None:
        linked = fetch_issue_metadata(repo_slug, linked_num)
        if linked and (linked.get("title") or "").strip():
            title_txt = str(linked["title"]).strip()
            body_txt = str(linked.get("body") or "").strip() or title_txt
            return (
                {
                    "title": title_txt,
                    "body": body_txt,
                },
                f"issue:{linked_num}",
            )
    return (
        {
            "title": str(pr_data["title"]).strip(),
            "body": sanitize_pr_body(str(pr_data.get("body") or "")),
        },
        f"pr:{pr_data['number']}",
    )


def ensure_bare_repo(repo_slug: str, merge_sha: str, *, cache_root: Path = DEFAULT_CACHE) -> tuple[Path, str]:
    """Ensure bare repo cache contains ``merge_sha`` and its first parent ``parent_sha``."""
    repos_dir = cache_root / "repos"
    repos_dir.mkdir(parents=True, exist_ok=True)
    bare_dir = repos_dir / f"{repo_slug.replace('/', '_')}.git"
    url = f"https://github.com/{repo_slug}.git"
    if not bare_dir.is_dir():
        _run(["git", "clone", "--bare", "--filter=blob:none", url, str(bare_dir)], timeout=600)
    try:
        _run(["git", f"--git-dir={bare_dir}", "fetch", "origin", merge_sha, "--depth=2"], timeout=300)
    except ReplayError:
        _run(["git", f"--git-dir={bare_dir}", "fetch", "origin"], timeout=600)
    parent_sha = _run(["git", f"--git-dir={bare_dir}", "rev-parse", "--verify", f"{merge_sha}^1"]).strip()
    return bare_dir, parent_sha


def ensure_python_env(
    repo_slug: str,
    deps: tuple[str, ...],
    *,
    dist_name: str | None = None,
    cache_root: Path = DEFAULT_CACHE,
) -> Path:
    """Create a cached tool-only venv (pytest + coverage + deps) with a cwd-relative src/.pth hook."""
    env_dir = cache_root / "envs" / repo_slug.replace("/", "_")
    marker = env_dir / ".ready_sha256"
    spec_hash = _sha256(json.dumps({"deps": sorted(deps), "dist": dist_name}).encode())
    if marker.is_file() and marker.read_text().strip() == spec_hash and (env_dir / "bin" / "python").is_file():
        return env_dir
    if env_dir.exists():
        shutil.rmtree(env_dir)
    env_dir.parent.mkdir(parents=True, exist_ok=True)
    uv = shutil.which("uv")
    if uv:
        _run([uv, "venv", "--python", sys.executable, str(env_dir)], timeout=120)
        if deps:
            _run([uv, "pip", "install", "--python", str(env_dir / "bin" / "python"), *deps], timeout=300)
    else:
        _run([sys.executable, "-m", "venv", str(env_dir)], timeout=120)
        if deps:
            _run([str(env_dir / "bin" / "pip"), "install", "-q", *deps], timeout=300)
    site_out = _run([str(env_dir / "bin" / "python"), "-c", "import site; print(site.getsitepackages()[0])"]).strip()
    site_dir = Path(site_out)
    pth = site_dir / "_autocode_oss_workspace.pth"
    pth.write_text(
        "import os, sys; [sys.path.insert(0, p) for p in (os.path.abspath('.'), os.path.abspath('src')) "
        "if os.path.isdir(p) and p not in sys.path]\n"
    )
    if dist_name and dist_name not in deps:
        dist_info = site_dir / f"{dist_name.replace('-', '_')}-25.1.0.dist-info"
        dist_info.mkdir(parents=True, exist_ok=True)
        (dist_info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {dist_name}\nVersion: 25.1.0\n")
    marker.write_text(spec_hash + "\n")
    return env_dir


def split_maintainer_diff(git_dir: Path, parent_sha: str, merge_sha: str) -> tuple[str, str, list[str], list[str]]:
    """Split ``parent_sha..merge_sha`` into (test_patch, impl_patch, test_files, impl_files)."""
    changed_raw = _run(["git", f"--git-dir={git_dir}", "diff", "--name-only", parent_sha, merge_sha])
    changed = [line.strip() for line in changed_raw.splitlines() if line.strip()]
    relevant = [p for p in changed if not policy.is_bookkeeping_path(p)]
    test_paths = sorted(p for p in relevant if policy.is_test_path(p))
    impl_paths = sorted(p for p in relevant if not policy.is_test_path(p))
    if not test_paths:
        raise ReplayError(f"Commit {merge_sha[:10]} touched zero test files; pick a PR with regression tests.")
    if not impl_paths:
        raise ReplayError(f"Commit {merge_sha[:10]} touched zero implementation files.")
    test_patch = _run(["git", f"--git-dir={git_dir}", "diff", "--binary", parent_sha, merge_sha, "--", *test_paths])
    impl_patch = _run(["git", f"--git-dir={git_dir}", "diff", "--binary", parent_sha, merge_sha, "--", *impl_paths])
    return test_patch, impl_patch, test_paths, impl_paths


def extract_commit_tree(git_dir: Path, commit_sha: str, dest: Path) -> None:
    proc = subprocess.run(
        ["git", f"--git-dir={git_dir}", "archive", "--format=tar", commit_sha],
        capture_output=True,
        check=True,
        timeout=600,
    )
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(proc.stdout)) as archive:
        archive.extractall(dest, filter="data")


def build_base_tests_archive(base_tree: Path, archive_path: Path) -> list[str]:
    """Archive all baseline test files so the oracle resets any candidate test edits cleanly."""
    recorded: list[str] = []
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive_path, "w") as tar:
        for path in sorted(base_tree.rglob("*")):
            if not path.is_file() or path.is_symlink():
                continue
            rel = path.relative_to(base_tree).as_posix()
            if policy.is_bookkeeping_path(rel):
                continue
            if policy.is_test_path(rel):
                tar.add(path, arcname=rel)
                recorded.append(rel)
    return recorded


def render_holdout_oracle(
    *,
    holdout_dir: Path,
    test_patch_sha256: str,
    base_tests_sha256: str,
    test_cmd: str,
    venv_bin: Path | None,
) -> str:
    """Render a standalone, tamper-checked oracle script that never mutates ``workspace``."""
    venv_str = str(venv_bin) if venv_bin is not None else ""
    return f'''"""Hermetic OSS PR holdout regression oracle generated by arena/oss_replay.py."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

HOLDOUT_DIR = Path({str(holdout_dir.resolve())!r})
TEST_PATCH = HOLDOUT_DIR / "maintainer_tests.patch"
BASE_TESTS_TAR = HOLDOUT_DIR / "base_tests.tar"
EXPECTED_PATCH_SHA = {test_patch_sha256!r}
EXPECTED_TAR_SHA = {base_tests_sha256!r}
TEST_CMD = {test_cmd!r}
VENV_BIN = {venv_str!r}

_BOOKKEEPING = frozenset({{".git", ".autocode", ".venv", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}})
_TEST_DIRS = frozenset({{"test", "tests", "__tests__", "testdata", "fixtures", "spec", "specs"}})
_TEST_FILE_RE = re.compile(
    r"(?:^test_.*\\.py$|.*_test\\.py$|^conftest\\.py$|.*_test\\.go$|.*_test\\.rs$"
    r"|.*\\.(?:test|spec)\\.[A-Za-z0-9]+$|.*Tests?\\.java$|.*_spec\\.rb$)"
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _is_bookkeeping(rel: str) -> bool:
    return any(p in _BOOKKEEPING for p in PurePosixPath(rel).parts)


def _is_test(rel: str) -> bool:
    norm = PurePosixPath(rel)
    if any(p.lower() in _TEST_DIRS for p in norm.parts[:-1]):
        return True
    return bool(_TEST_FILE_RE.match(norm.name))


def main() -> int:
    if _sha256(TEST_PATCH) != EXPECTED_PATCH_SHA or _sha256(BASE_TESTS_TAR) != EXPECTED_TAR_SHA:
        raise RuntimeError("Holdout patch or baseline test archive was tampered with")
    workspace = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory(prefix="oss-holdout-") as tmp:
        scratch = Path(tmp) / "tree"
        scratch.mkdir()
        for src in workspace.rglob("*"):
            rel = src.relative_to(workspace).as_posix()
            if _is_bookkeeping(rel):
                continue
            dst = scratch / rel
            if src.is_dir() and not src.is_symlink():
                dst.mkdir(parents=True, exist_ok=True)
            elif src.is_symlink():
                dst.parent.mkdir(parents=True, exist_ok=True)
                os.symlink(os.readlink(src), dst)
            elif src.is_file():
                if _is_test(rel):
                    continue
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)

        with tarfile.open(BASE_TESTS_TAR, "r") as tar:
            tar.extractall(scratch, filter="data")

        subprocess.run(["git", "-C", str(scratch), "init", "-q"], check=True, capture_output=True)
        apply_proc = subprocess.run(
            ["git", "-C", str(scratch), "apply", "--whitespace=nowarn", str(TEST_PATCH)],
            capture_output=True,
            text=True,
        )
        if apply_proc.returncode != 0:
            print(json.dumps({{"checks": [{{"name": "maintainer_holdout_tests", "ok": False}}]}}))
            return 0

        env = dict(os.environ)
        if VENV_BIN:
            env["PATH"] = VENV_BIN + os.pathsep + env.get("PATH", "")
            env["VIRTUAL_ENV"] = str(Path(VENV_BIN).parent)
        proc = subprocess.run(
            ["bash", "-c", TEST_CMD],
            cwd=scratch,
            env=env,
            capture_output=True,
            text=True,
        )
        print(json.dumps({{"checks": [{{"name": "maintainer_holdout_tests", "ok": proc.returncode == 0}}]}}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def ingest_case_from_git(
    *,
    arena_dir: Path,
    case_id: str,
    repo_slug: str,
    git_dir: Path,
    parent_sha: str,
    merge_sha: str,
    issue_payload: dict,
    test_cmd: str,
    split: str = "holdout",
    oracle_timeout: int = 120,
    venv_bin: Path | None = None,
    metadata: dict | None = None,
) -> dict:
    """Prepare leak-free frozen baseline/reference trees and ingest a verified PR replay case into Arena."""
    arena_dir = arena_dir.resolve()
    if not (arena_dir / "catalog.json").is_file():
        _run([sys.executable, str(ARENA_CLI), "--arena", str(arena_dir), "init"])

    test_patch, impl_patch, test_paths, impl_paths = split_maintainer_diff(git_dir, parent_sha, merge_sha)
    holdout_dir = arena_dir / "holdouts" / case_id
    if holdout_dir.exists():
        raise ReplayError(f"Holdout directory already exists: {holdout_dir}")
    holdout_dir.mkdir(parents=True)

    source_dir = arena_dir / "sources" / case_id
    ref_dir = arena_dir / "references" / case_id
    base_extract = holdout_dir / "base_extract"
    extract_commit_tree(git_dir, parent_sha, source_dir)
    extract_commit_tree(git_dir, parent_sha, base_extract)
    extract_commit_tree(git_dir, merge_sha, ref_dir)

    # Initialize source_dir as a single-commit repo at parent_sha? Wait: Arena's `ingest --base`
    # checks the exact SHA in `--repository`, while `checkout()` archives only that tree!
    # Using a minimal repo containing ONLY parent_sha's tree? No: Arena's `ingest` checks
    # `rev-parse --verify <base>^{commit}` against `--repository` and `checkout()` runs `git archive <base>`
    # into a fresh 1-commit workspace, so passing `git_dir` (or a shallow repo with parent_sha) as
    # `--repository` NEVER exposes `git_dir` to candidate workspaces! Let's verify: `checkout()` runs
    # `git archive` and `git init -q` inside `attempts/<id>/workspace`.
    shutil.rmtree(source_dir)

    test_patch_path = holdout_dir / "maintainer_tests.patch"
    impl_patch_path = holdout_dir / "maintainer_impl.patch"
    base_tests_tar = holdout_dir / "base_tests.tar"
    test_patch_path.write_text(test_patch)
    impl_patch_path.write_text(impl_patch)
    build_base_tests_archive(base_extract, base_tests_tar)
    shutil.rmtree(base_extract)

    oracle_src = render_holdout_oracle(
        holdout_dir=holdout_dir,
        test_patch_sha256=_sha256(test_patch_path.read_bytes()),
        base_tests_sha256=_sha256(base_tests_tar.read_bytes()),
        test_cmd=test_cmd,
        venv_bin=venv_bin,
    )
    staging_oracle = holdout_dir / "oracle.py"
    staging_oracle.write_text(oracle_src)
    staging_issue = holdout_dir / "issue.json"
    staging_issue.write_text(json.dumps(issue_payload, indent=2) + "\n")

    impl_stats = policy.patch_impl_stats(impl_patch)
    meta_doc = {
        "case_id": case_id,
        "repo_slug": repo_slug,
        "parent_sha": parent_sha,
        "merge_sha": merge_sha,
        "test_cmd": test_cmd,
        "venv_bin": str(venv_bin) if venv_bin is not None else None,
        "maintainer_test_files": test_paths,
        "maintainer_impl_files": impl_paths,
        "maintainer_impl_loc": impl_stats["impl_loc"],
        **(metadata or {}),
    }
    (holdout_dir / "pr_metadata.json").write_text(json.dumps(meta_doc, indent=2) + "\n")

    note = f"Run the local unit test suite with `{test_cmd}` to verify your fix and regression tests."
    ingest_out = _run(
        [
            sys.executable,
            str(ARENA_CLI),
            "--arena",
            str(arena_dir),
            "ingest",
            case_id,
            "--repository",
            str(git_dir),
            "--base",
            parent_sha,
            "--issue",
            f"{repo_slug}@{parent_sha}",
            "--issue-file",
            str(staging_issue),
            "--note",
            note,
            "--oracle",
            str(staging_oracle),
            "--reference",
            str(ref_dir),
            "--check",
            "maintainer_holdout_tests",
            "--split",
            split,
            "--oracle-timeout",
            str(oracle_timeout),
        ],
        timeout=2 * oracle_timeout + 600,
    )
    res = json.loads(ingest_out)
    return {**res, **meta_doc}


def ingest_github_pr(
    *,
    arena_dir: Path,
    repo_slug: str,
    pr_number: int,
    case_id: str | None = None,
    test_cmd: str | None = None,
    issue_number: int | None = None,
    split: str = "holdout",
    oracle_timeout: int = 120,
    cache_root: Path = DEFAULT_CACHE,
) -> dict:
    spec = CURATED_REPOS.get(repo_slug)
    resolved_cmd = test_cmd or (spec.test_cmd if spec else None)
    if not resolved_cmd:
        raise ReplayError(f"Unknown default test command for {repo_slug}; pass --test-cmd.")
    cid = case_id or default_case_id(repo_slug, pr_number)
    pr_data = fetch_pr_metadata(repo_slug, pr_number)
    merge_sha = pr_data["mergeCommit"]["oid"]
    issue_override = fetch_issue_metadata(repo_slug, issue_number) if issue_number else None
    issue_payload, brief_source = build_problem_brief(repo_slug, pr_data, issue_override=issue_override)
    bare_dir, parent_sha = ensure_bare_repo(repo_slug, merge_sha, cache_root=cache_root)
    venv_bin: Path | None = None
    if spec and spec.language == "python":
        env_dir = ensure_python_env(
            repo_slug,
            spec.python_deps,
            dist_name=spec.dist_name or repo_slug.split("/")[-1],
            cache_root=cache_root,
        )
        venv_bin = env_dir / "bin"
    return ingest_case_from_git(
        arena_dir=arena_dir,
        case_id=cid,
        repo_slug=repo_slug,
        git_dir=bare_dir,
        parent_sha=parent_sha,
        merge_sha=merge_sha,
        issue_payload=issue_payload,
        test_cmd=resolved_cmd,
        split=split,
        oracle_timeout=oracle_timeout,
        venv_bin=venv_bin,
        metadata={
            "pr_number": pr_number,
            "pr_url": pr_data.get("url"),
            "brief_source": brief_source,
        },
    )


def format_pair_box(case_meta: dict, row: dict) -> str:
    """Format an oss_replay.sh-style scorecard block for a single attempt."""
    m_files = row.get("maintainer_impl_files") or case_meta.get("maintainer_impl_files") or []
    a_files = row.get("agent_impl_files") or []
    overlap = row.get("impl_file_overlap")
    if overlap is None:
        overlap = len(set(m_files) & set(a_files))
    m_loc = row.get("maintainer_impl_loc")
    if m_loc is None:
        m_loc = case_meta.get("maintainer_impl_loc", 0)
    a_loc = row.get("agent_impl_loc", 0)
    br = row.get("bloat_ratio")
    br_str = f"{br:.2f}x" if isinstance(br, (int, float)) else "N/A"
    elapsed = row.get("elapsed_seconds") or 0.0
    cost = policy.extract_cost_usd(row.get("usage")) if row.get("estimated_usd") is None else row.get("estimated_usd")
    cost_str = f"${cost:.2f}" if isinstance(cost, (int, float)) else "N/A"
    slug = case_meta.get("repo_slug", row.get("case_id"))
    pr_num = case_meta.get("pr_number")
    header = f"{slug}#{pr_num}" if pr_num else str(row.get("case_id"))
    return "\n".join(
        [
            "================================================================",
            f"OSS REPLAY SCORECARD: {header} [{row.get('cohort')}]",
            f"URL:                  {case_meta.get('pr_url') or 'local'}",
            f"Parent -> Merged:     {str(case_meta.get('parent_sha', ''))[:10]} -> {str(case_meta.get('merge_sha', ''))[:10]}",
            "----------------------------------------------------------------",
            f"Holdout Verdict:      {row.get('verdict')}",
            f"Wall-Clock Runtime:   {elapsed:.1f}s | Est. Cost: {cost_str}",
            f"Impl Files Touched:   Maintainer={len(m_files)} | Agent={len(a_files)} | Exact Overlap={overlap}/{len(m_files)}",
            f"Impl Lines Changed:   Maintainer={m_loc} LOC | Agent={a_loc} LOC (Bloat Ratio: {br_str})",
            "================================================================",
        ]
    )


def run_benchmark_arm(
    *,
    arena_dir: Path,
    case_id: str,
    cohort: str,
    arm: str,
    provider: str = "claude",
    agent_cmd: str | None = None,
    agent_model: str | None = None,
    extra_options: list[str] | None = None,
    timeout: int = 1200,
    oracle_timeout: int = 120,
    live: bool = True,
) -> dict:
    arena_dir = arena_dir.resolve()
    meta_path = arena_dir / "holdouts" / case_id / "pr_metadata.json"
    case_meta = json.loads(meta_path.read_text()) if meta_path.is_file() else {}
    env = dict(os.environ)
    venv_bin = case_meta.get("venv_bin")
    if isinstance(venv_bin, str) and venv_bin and Path(venv_bin).is_dir():
        env["PATH"] = venv_bin + os.pathsep + env.get("PATH", "")

    cmd = [
        sys.executable,
        str(ARENA_CLI),
        "--arena",
        str(arena_dir),
        "run",
        case_id,
        "--cohort",
        cohort,
        "--arm",
        arm,
        "--timeout",
        str(timeout),
        "--oracle-timeout",
        str(oracle_timeout),
    ]
    if live:
        cmd.append("--i-authorize-live-model-spend")
    else:
        cmd.append("--fixture")
    if arm == "autocode":
        cmd.append("--approve-benchmark-plans")
        opts = [f"--provider={provider}", "--max-cost-usd=0"]
        test_cmd = case_meta.get("test_cmd")
        if isinstance(test_cmd, str) and test_cmd:
            opts.append(f"--test-command={test_cmd}")
        opts.extend(extra_options or [])
        for opt in opts:
            cmd.append(f"--option={opt}")
    else:
        if agent_cmd:
            cmd.extend(["--agent-cmd", agent_cmd])
        if agent_model:
            cmd.extend(["--agent-model", agent_model])

    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout + oracle_timeout + 180)
    stdout = proc.stdout.strip()
    if not stdout:
        raise ReplayError(f"Arena run produced no JSON output (exit {proc.returncode}): {proc.stderr.strip()}")
    row = json.loads(stdout.splitlines()[-1])
    print(format_pair_box(case_meta, row), flush=True)
    return row


def discover_prs(repo_slug: str, limit: int = 20) -> list[dict]:
    out = _run(
        [
            "gh",
            "pr",
            "list",
            "--repo",
            repo_slug,
            "--state",
            "merged",
            "--search",
            "fix in:title",
            "--limit",
            str(limit),
            "--json",
            "number,title,additions,deletions,files,mergeCommit,url",
        ]
    )
    items = json.loads(out)
    candidates: list[dict] = []
    for pr in items:
        if not pr.get("mergeCommit"):
            continue
        adds = int(pr.get("additions") or 0)
        if adds < 4 or adds >= 150:
            continue
        paths = [str(f.get("path") or "") for f in (pr.get("files") or [])]
        if any(policy.is_test_path(p) for p in paths) and any(not policy.is_test_path(p) for p in paths):
            candidates.append(pr)
    return candidates


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)

    disc = sub.add_parser("discover", help="list small merged bug-fix PRs with regression tests")
    disc.add_argument("--repo", action="append", help="owner/repo (repeatable; defaults to all 10 curated repos)")
    disc.add_argument("--limit", type=int, default=20, help="PR search limit per repo")

    ing = sub.add_parser("ingest", help="ingest a merged GitHub PR into an Arena store with holdout tests")
    ing.add_argument("repo", help="owner/repo (e.g. go-chi/chi)")
    ing.add_argument("pr", type=int, help="merged PR number")
    ing.add_argument("--arena", type=Path, default=ROOT / ".autocode" / "oss-arena", help="Arena directory")
    ing.add_argument("--case-id", help="explicit Arena case ID")
    ing.add_argument("--test-cmd", help="override local unit test command")
    ing.add_argument("--issue-number", type=int, help="explicit linked bug-report issue number")
    ing.add_argument("--split", choices=("development", "regression", "holdout"), default="holdout")
    ing.add_argument("--oracle-timeout", type=int, default=120)

    run = sub.add_parser("run", help="run head-to-head benchmark cohorts on ingested Arena cases")
    run.add_argument("cases", nargs="+", help="Arena case ID(s) to run")
    run.add_argument("--arena", type=Path, default=ROOT / ".autocode" / "oss-arena", help="Arena directory")
    run.add_argument(
        "--arms",
        default="single,autocode",
        help="comma-separated arms to run: single,fresh-review,autocode (default: single,autocode)",
    )
    run.add_argument("--provider", default="claude", help="AutoCode provider for autocode arm (default: claude)")
    run.add_argument("--agent-cmd", help="override CLI command for single/fresh-review arms")
    run.add_argument("--agent-model", help="model name for single/fresh-review arms")
    run.add_argument("--cohort-prefix", default="claude", help="cohort prefix (e.g. claude-single, claude-autocode)")
    run.add_argument("--option", action="append", default=[], help="extra --option forwarded to AutoCode arm")
    run.add_argument("--timeout", type=int, default=1200)
    run.add_argument("--oracle-timeout", type=int, default=120)
    run.add_argument("--out", type=Path, help="output Markdown scorecard path")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.action == "discover":
            repos = args.repo or list(CURATED_REPOS)
            for slug in repos:
                print(f"=== {slug} ===")
                for pr in discover_prs(slug, limit=args.limit)[:8]:
                    print(f"  #{pr['number']} (+{pr['additions']}/-{pr['deletions']}): {pr['title']}")
            return 0
        if args.action == "ingest":
            res = ingest_github_pr(
                arena_dir=args.arena,
                repo_slug=args.repo,
                pr_number=args.pr,
                case_id=args.case_id,
                test_cmd=args.test_cmd,
                issue_number=args.issue_number,
                split=args.split,
                oracle_timeout=args.oracle_timeout,
            )
            print(json.dumps(res, indent=2))
            return 0
        if args.action == "run":
            arms = [a.strip() for a in args.arms.split(",") if a.strip()]
            cohorts_run: list[str] = []
            for arm in arms:
                cohort = f"{args.cohort_prefix}-{arm}"
                if cohort not in cohorts_run:
                    cohorts_run.append(cohort)
                for cid in args.cases:
                    run_benchmark_arm(
                        arena_dir=args.arena,
                        case_id=cid,
                        cohort=cohort,
                        arm=arm,
                        provider=args.provider,
                        agent_cmd=args.agent_cmd,
                        agent_model=args.agent_model,
                        extra_options=args.option,
                        timeout=args.timeout,
                        oracle_timeout=args.oracle_timeout,
                        live=True,
                    )
            sc_cmd = [
                sys.executable,
                str(ARENA_CLI),
                "--arena",
                str(args.arena.resolve()),
                "scorecard",
                "--markdown",
            ]
            for c in cohorts_run:
                sc_cmd.extend(["--cohort", c])
            if args.out is not None:
                sc_cmd.extend(["--out", str(args.out)])
            md = _run(sc_cmd)
            print("\n" + md, end="")
            return 0
    except ReplayError as err:
        parser.exit(1, f"oss_replay error: {err}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
