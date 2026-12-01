import contextlib
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("release_notes", ROOT / "scripts" / "release_notes.py")
assert SPEC and SPEC.loader
notes = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(notes)

CHANGELOG = """# Changelog

## [Unreleased]

### Added
- Something not yet released.

## [0.11.1] - 2026-11-25

### Fixed
- The newest fix.

## [0.11.0] - 2026-11-24

### Added
- The older feature.
"""


class ReleaseNotesTests(unittest.TestCase):
    def test_prints_only_that_versions_section(self):
        self.assertEqual("### Fixed\n- The newest fix.\n", notes.section(CHANGELOG, "0.11.1"))
        self.assertEqual("### Added\n- The older feature.\n", notes.section(CHANGELOG, "0.11.0"))

    def test_a_version_without_notes_is_refused(self):
        for version in ("0.9.0", "0.11"):
            with self.subTest(version=version), self.assertRaisesRegex(SystemExit, f"no notes for {version}"):
                notes.section(CHANGELOG, version)
        empty = "## [0.12.0] - 2026-12-01\n\n## [0.11.1] - 2026-11-25\n- Fix.\n"
        with self.assertRaisesRegex(SystemExit, "no notes for 0.12.0"):
            notes.section(empty, "0.12.0")

    def test_the_tag_name_is_accepted(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "CHANGELOG.md"
        path.write_text(CHANGELOG, encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(0, notes.main(["v0.11.1", "--changelog", str(path)]))
        self.assertEqual("### Fixed\n- The newest fix.\n", out.getvalue())

    def test_notes_longer_than_a_github_release_keep_whole_entries_and_link_the_rest(self):
        entries = "### Added\n" + "".join(f"- Entry {n} {'x' * 40}\n" for n in range(100))
        self.assertEqual(entries, notes.fit(entries, "0.11.0", limit=len(entries)))
        cut = notes.fit(entries, "0.11.0", limit=1000)
        self.assertLessEqual(len(cut), 1000)
        kept, link = cut.split("\n\nThese notes are cut", 1)
        self.assertTrue(entries.startswith(kept + "\n- "))
        self.assertIn("https://github.com/charlieanna/autocode/blob/v0.11.0/CHANGELOG.md", link)

    def test_every_released_version_in_this_changelog_has_notes(self):
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        versions = [m["version"] for m in map(notes.HEADING.match, changelog.splitlines()) if m]
        released = [version for version in versions if version != "Unreleased"]
        self.assertIn("0.11.1", released)
        for version in released:
            with self.subTest(version=version):
                self.assertTrue(notes.section(changelog, version).strip())
                self.assertLessEqual(len(notes.fit(notes.section(changelog, version), version)), notes.MAX_BODY)


if __name__ == "__main__":
    unittest.main()
