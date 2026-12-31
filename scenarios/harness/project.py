"""Materialize a scenario's starting project as a fresh Git repository."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .oracle import IGNORED

GIT_IDENTITY = ["-c", "user.name=Scenario", "-c", "user.email=scenario@example.test"]
# The person at the terminal. Every scenario project configures this Git identity, so AutoCode records it as who
# approved (#722) and harness.approval_provenance requires exactly it. It is not the seed's author, so a record
# that named the last commit's author instead of the configured identity would not pass.
PERSON_NAME = "Scenario Person"
PERSON_EMAIL = "person@scenario.example.test"
# A commit starts `git maintenance run --auto --detach`. On Git 2.55 it can repack while a copy or a
# cleanup walks .git (docs/bugs/git-background-repack-cleanup-race.md).
NO_MAINTENANCE = ["-c", "maintenance.auto=false", "-c", "gc.auto=0"]


def git(project: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(project), *GIT_IDENTITY, *args], check=True, capture_output=True, text=True
    ).stdout


def without_maintenance(project: Path) -> Path:
    """Keep later commits in a test fixture from starting background maintenance, so the fixture can
    be copied or deleted at once. Scenario runs keep Git's default."""
    git(project, "config", "maintenance.auto", "false")
    git(project, "config", "gc.auto", "0")
    return project


def materialize(seed: Path, project: Path, *overlays: Path, npm_setup: bool = False, go_setup: bool = False) -> Path:
    """Copy and commit the seed, then lay overlays on top without committing them. The seed commit
    starts no background maintenance. The only setting added to the project's own Git configuration
    is the person's identity (PERSON_NAME, PERSON_EMAIL), which AutoCode records for each approval."""
    if seed.is_dir():
        shutil.copytree(seed, project, ignore=IGNORED)
    else:
        project.mkdir(parents=True)
    git(project, "init", "-q", "-b", "main")
    git(project, "config", "user.name", PERSON_NAME)
    git(project, "config", "user.email", PERSON_EMAIL)
    # Every seed file is committed, even one the seed's own ignore rules match: a real repository tracks
    # such files (Docutils' test/functional/output/README.rst keeps the directory its suite writes into), and
    # a seed commit without them is not the repository it pins (#2944). Those rules still keep what a run
    # writes later out of the change.
    git(project, "add", "-A", "--force")
    git(project, *NO_MAINTENANCE, "commit", "-q", "--allow-empty", "-m", "Scenario seed")
    if go_setup:
        # Only the pinned seed determines the module graph, even for a broken or reference overlay.
        for name in ("go.mod", "go.sum"):
            if (seed / name).is_symlink() or not (seed / name).is_file():
                raise ValueError(f"Go setup needs a regular pinned {name}")
        if (project / "vendor").exists():
            raise ValueError("Go setup refuses to overwrite an existing vendor directory")
        with tempfile.TemporaryDirectory() as home:
            env = {
                "PATH": os.environ["PATH"],
                "HOME": home,
                "GOENV": "off",
                "GOWORK": "off",
                "GOTOOLCHAIN": "local",
                "GOPROXY": "https://proxy.golang.org",
                "GOFLAGS": "-modcacherw",
            }
            # Otherwise even a rejected manifest can leave a telemetry child writing during HOME cleanup.
            subprocess.run(["go", "telemetry", "off"], cwd=home, env=env, check=True, timeout=30)
            manifest = subprocess.check_output(["go", "mod", "edit", "-json"], cwd=project, env=env, timeout=30)
            if any(not entry["New"].get("Version") for entry in json.loads(manifest).get("Replace") or []):
                raise ValueError("Go setup refuses local module replacements")
            subprocess.run(["go", "mod", "vendor"], cwd=project, env=env, check=True, timeout=180)
        for name in ("go.mod", "go.sum"):
            if (project / name).read_bytes() != (seed / name).read_bytes():
                raise ValueError(f"Go setup changed the pinned {name}")
        with (project / ".git/info/exclude").open("a") as exclude:
            exclude.write("\n/vendor/\n")
    for overlay in overlays:
        shutil.copytree(overlay, project, dirs_exist_ok=True, ignore=IGNORED)
    if npm_setup:
        from .npm_dependencies import prepare

        prepare(seed, project)
    return project


def overlay_paths(overlay: Path) -> list[str]:
    return sorted(
        str(path.relative_to(overlay))
        for path in overlay.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts and ".fake-turns" not in path.parts
    )
