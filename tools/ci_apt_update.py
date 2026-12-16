"""Refresh only official Ubuntu archive sources for Linux CI boundary setup (#4617).

GitHub's Ubuntu runners preinstall third-party APT repositories (such as
packages.microsoft.com) that AutoCode's native boundary setup does not use and
that can return HTTP 403. Keep signature verification enabled and fail on any
official Ubuntu archive error.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

_DEB822_URI = re.compile(r"(?im)^URIs:\s*\S")
_DEB822_DISABLED = re.compile(r"(?im)^Enabled:\s*no\s*$")
_LIST_ENTRY = re.compile(r"^\s*deb(?:-src)?\s+\S")


def _has_active_deb822(path: Path) -> bool:
    if not path.is_file():
        return False
    lines = [
        line
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
        if not line.lstrip().startswith("#")
    ]
    stanzas = re.split(r"\n\s*\n", "\n".join(lines).strip())
    return any(
        _DEB822_URI.search(stanza) and not _DEB822_DISABLED.search(stanza) for stanza in stanzas if stanza.strip()
    )


def _has_active_list(path: Path) -> bool:
    if not path.is_file():
        return False
    return any(_LIST_ENTRY.match(line) for line in path.read_text(encoding="utf-8", errors="replace").splitlines())


def update() -> None:
    """Run ``sudo apt-get update -q`` against official Ubuntu APT sources only."""
    etc = Path(os.environ.get("AUTOCODE_CI_APT_ETC") or "/etc/apt")
    ubuntu_sources = etc / "sources.list.d" / "ubuntu.sources"
    sources_list = etc / "sources.list"
    if _has_active_deb822(ubuntu_sources):
        with tempfile.TemporaryDirectory(prefix="autocode-apt-") as directory:
            parts = Path(directory)
            parts.chmod(0o755)
            target = parts / "ubuntu.sources"
            shutil.copyfile(ubuntu_sources, target)
            target.chmod(0o644)
            subprocess.run(
                [
                    "sudo",
                    "apt-get",
                    "update",
                    "-q",
                    "-o",
                    "Dir::Etc::sourcelist=/dev/null",
                    "-o",
                    f"Dir::Etc::sourceparts={parts}",
                ],
                check=True,
            )
            return
    if _has_active_list(sources_list):
        subprocess.run(
            [
                "sudo",
                "apt-get",
                "update",
                "-q",
                "-o",
                f"Dir::Etc::sourcelist={sources_list}",
                "-o",
                "Dir::Etc::sourceparts=-",
            ],
            check=True,
        )
        return
    subprocess.run(["sudo", "apt-get", "update", "-q"], check=True)


if __name__ == "__main__":
    update()
