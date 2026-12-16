"""Refresh only official Ubuntu archive sources for Linux CI boundary setup (#4617).

GitHub's Ubuntu runners preinstall third-party APT repositories (such as
packages.microsoft.com) that AutoCode's native boundary setup does not use and
that can return HTTP 403. Keep signature verification enabled and fail on any
official Ubuntu archive error.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path


def update(*, apt_etc: Path | None = None, run=subprocess.run) -> list[str]:
    """Run ``sudo apt-get update -q`` against official Ubuntu APT sources only."""
    etc = Path(apt_etc or os.environ.get("AUTOCODE_CI_APT_ETC") or "/etc/apt")
    ubuntu_sources = etc / "sources.list.d" / "ubuntu.sources"
    sources_list = etc / "sources.list"
    if ubuntu_sources.is_file():
        with tempfile.TemporaryDirectory(prefix="autocode-apt-") as directory:
            parts = Path(directory)
            parts.chmod(0o755)
            target = parts / "ubuntu.sources"
            shutil.copyfile(ubuntu_sources, target)
            target.chmod(0o644)
            command = [
                "sudo",
                "apt-get",
                "update",
                "-q",
                "-o",
                "Dir::Etc::sourcelist=/dev/null",
                "-o",
                f"Dir::Etc::sourceparts={parts}",
            ]
            run(command, check=True)
            return command
    if sources_list.is_file():
        command = [
            "sudo",
            "apt-get",
            "update",
            "-q",
            "-o",
            f"Dir::Etc::sourcelist={sources_list}",
            "-o",
            "Dir::Etc::sourceparts=-",
        ]
        run(command, check=True)
        return command
    command = ["sudo", "apt-get", "update", "-q"]
    run(command, check=True)
    return command


if __name__ == "__main__":
    update()
