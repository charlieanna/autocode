#!/usr/bin/env python3
"""Print one version's section of CHANGELOG.md, for the GitHub release of that tag.

    python3 scripts/release_notes.py 0.11.1 > notes.md

The publish workflow runs it for the pushed tag (docs/releasing.md). `gh skill install` takes a
repository's latest GitHub release, so a tag without a release leaves the skill an older version
behind PyPI. It refuses a version the changelog has no section for, so a release never ships with
empty notes.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HEADING = re.compile(r"^## \[(?P<version>[^\]]+)\]")


def section(changelog: str, version: str) -> str:
    """The lines under ``## [version]`` up to the next ``## [`` heading, without the heading itself."""
    lines: list[str] = []
    found = False
    for line in changelog.splitlines():
        match = HEADING.match(line)
        if match:
            if found:
                break
            found = match["version"] == version
            continue
        if found:
            lines.append(line)
    text = "\n".join(lines).strip()
    if not found or not text:
        raise SystemExit(f"CHANGELOG.md has no notes for {version}")
    return text + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("version", help="the release version, with or without a leading v")
    parser.add_argument("--changelog", type=Path, default=ROOT / "CHANGELOG.md")
    args = parser.parse_args(argv)
    sys.stdout.write(section(args.changelog.read_text(encoding="utf-8"), args.version.removeprefix("v")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
