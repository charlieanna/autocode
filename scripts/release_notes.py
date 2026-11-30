#!/usr/bin/env python3
"""Print one version's section of CHANGELOG.md, for the GitHub release of that tag.

    python3 scripts/release_notes.py 0.11.1 > notes.md

The publish workflow runs it for the pushed tag (docs/releasing.md). `gh skill install` takes a
repository's latest GitHub release, so a tag without a release leaves the skill an older version
behind PyPI. It refuses a version the changelog has no section for, so a release never ships with
empty notes. GitHub refuses a release body over MAX_BODY characters (0.11.0's section is about
283,000), so a longer section keeps its whole entries up to that size and ends with a link to the rest.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HEADING = re.compile(r"^## \[(?P<version>[^\]]+)\]")
# GitHub's limit on a release body, in characters ("body is too long (maximum is 125000 characters)").
MAX_BODY = 125_000
REST = "\n\nThese notes are cut to fit a GitHub release. The rest are in [CHANGELOG.md]({url}).\n"
CHANGELOG_URL = "https://github.com/charlieanna/autocode/blob/v{version}/CHANGELOG.md"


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


def fit(notes: str, version: str, limit: int = MAX_BODY) -> str:
    """``notes`` as they are when they fit, else their whole entries up to ``limit`` and a link to the rest."""
    if len(notes) <= limit:
        return notes
    rest = REST.format(url=CHANGELOG_URL.format(version=version))
    budget = limit - len(rest)
    # Cut before an entry or a heading, so no entry is left half-written.
    cut = max(notes.rfind("\n- ", 0, budget), notes.rfind("\n### ", 0, budget))
    if cut <= 0:
        cut = notes.rfind("\n", 0, budget)
    return notes[: max(cut, 0)].rstrip() + rest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("version", help="the release version, with or without a leading v")
    parser.add_argument("--changelog", type=Path, default=ROOT / "CHANGELOG.md")
    args = parser.parse_args(argv)
    version = args.version.removeprefix("v")
    sys.stdout.write(fit(section(args.changelog.read_text(encoding="utf-8"), version), version))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
