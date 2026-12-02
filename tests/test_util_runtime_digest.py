"""The runtime source digest hashes the sources once per change, not once per call (#4305).

`autocode runs --all --json` asked for it once per run it listed (13 times in one inventory on the
person's Mac, 1.2 s of 6.6 s), always for the same ``tools/``. It must still change when a source
changes, so a repaired runner keeps expiring a held response.
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import autocode_util as util


class RuntimeDigestTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="runtime-digest-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "a.py").write_text("A = 1\n")
        (self.root / "pkg").mkdir()
        (self.root / "pkg" / "b.py").write_text("B = 2\n")

    def uncached(self):
        return util.digest({str(p.relative_to(self.root)): util.file_hash(p) for p in sorted(self.root.rglob("*.py"))})

    def test_a_repeated_call_reads_no_source_again(self):
        first = util.runtime_source_digest(self.root)
        self.assertEqual(self.uncached(), first)
        with patch.object(util, "file_hash", side_effect=AssertionError("hashed again")):
            for _ in range(13):
                self.assertEqual(first, util.runtime_source_digest(self.root))

    def test_a_changed_added_or_removed_source_changes_the_digest(self):
        before = util.runtime_source_digest(self.root)
        source = self.root / "a.py"
        source.write_text("A = 9\n")  # same size: only the modification time tells
        stat = source.stat()
        os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
        changed = util.runtime_source_digest(self.root)
        self.assertNotEqual(before, changed)
        self.assertEqual(self.uncached(), changed)
        (self.root / "pkg" / "c.py").write_text("C = 3\n")
        added = util.runtime_source_digest(self.root)
        self.assertNotIn(added, (before, changed))
        self.assertEqual(self.uncached(), added)
        (self.root / "pkg" / "c.py").unlink()
        self.assertEqual(changed, util.runtime_source_digest(self.root))

    def test_the_real_runtime_digest_is_unchanged(self):
        tools = Path(util.__file__).resolve().parent
        expected = util.digest({str(p.relative_to(tools)): util.file_hash(p) for p in sorted(tools.rglob("*.py"))})
        self.assertEqual(expected, util.runtime_source_digest())
        self.assertEqual(expected, util.runtime_source_digest(tools))


if __name__ == "__main__":
    unittest.main()
