import json
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from safezip import extract


def _patch_zip_file_size(archive_path, declared_size):
    """Rewrite the single member's uncompressed size in local and central headers."""
    data = bytearray(archive_path.read_bytes())
    l_idx = data.index(b"PK\x03\x04")
    struct.pack_into("<I", data, l_idx + 22, declared_size)
    c_idx = data.index(b"PK\x01\x02")
    struct.pack_into("<I", data, c_idx + 24, declared_size)
    archive_path.write_bytes(bytes(data))


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        if hasattr(signal, "SIGALRM"):
            previous = signal.signal(signal.SIGALRM, self._on_timeout)
            signal.alarm(5)
            self.addCleanup(signal.signal, signal.SIGALRM, previous)
            self.addCleanup(signal.alarm, 0)

    @staticmethod
    def _on_timeout(_signum, _frame):
        raise AssertionError("operation timed out")

    def test_00_bounded_extract_completes_for_files_empty_and_directories(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            archive = root / "input.zip"
            target = root / "output"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("dir/", "")
                z.writestr("src/main.txt", "hello")
                z.writestr("empty.txt", "")
            code = (
                "import json, sys; from pathlib import Path; from safezip import extract; "
                "files = extract(sys.argv[1], sys.argv[2]); "
                "print(json.dumps([files, (Path(sys.argv[2]) / 'src/main.txt').read_text()]))"
            )
            proc = subprocess.run(
                [sys.executable, "-c", code, str(archive), str(target)],
                capture_output=True,
                text=True,
                timeout=3,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout), [["empty.txt", "src/main.txt"], "hello"])

    def test_nested_files_extract(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            archive = root / "input.zip"
            target = root / "output"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("empty_dir/", "")
                z.writestr("payload_dir/", "directory-payload")
                z.writestr("src/", "")
                z.writestr("src/main.txt", "hello")
                z.writestr("empty.txt", "")
            self.assertEqual(extract(archive, target, max_bytes=5), ["empty.txt", "src/main.txt"])
            self.assertEqual((target / "src/main.txt").read_text(), "hello")
            self.assertTrue((target / "empty_dir").is_dir())

            empty_zip = root / "empty.zip"
            with zipfile.ZipFile(empty_zip, "w"):
                pass
            self.assertEqual(extract(empty_zip, root / "empty_out", max_bytes=0), [])

    def test_destination_and_archive_defenses(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            good = root / "good.zip"
            with zipfile.ZipFile(good, "w") as z:
                z.writestr("a.txt", "ok")
            empty_zip = root / "empty.zip"
            with zipfile.ZipFile(empty_zip, "w"):
                pass

            with self.assertRaises(ValueError):
                extract(empty_zip, root / "neg", max_bytes=-1)
            real_parent = root / "real_parent"
            real_parent.mkdir()
            link_parent = root / "link_parent"
            link_parent.symlink_to(real_parent)
            with self.assertRaises(ValueError):
                extract(good, link_parent / "out")
            with self.assertRaises(ValueError) as missing_err:
                extract(good, root / "missing_parent" / "out")
            self.assertIsNone(missing_err.exception.__cause__)
            non_empty = root / "non_empty"
            non_empty.mkdir()
            (non_empty / "existing").write_text("x")
            with self.assertRaises(ValueError) as non_empty_err:
                extract(good, non_empty)
            self.assertIsNone(non_empty_err.exception.__cause__)

            not_a_zip = root / "bad.zip"
            not_a_zip.write_text("not a zip")
            with self.assertRaises(ValueError):
                extract(not_a_zip, root / "bad_out")

            for name, builder in (
                ("traversal", lambda z: z.writestr("../escape.txt", "x")),
                (
                    "symlink",
                    lambda z: z.writestr(
                        self._info("link.txt", (stat.S_IFLNK | 0o777) << 16),
                        "target",
                    ),
                ),
                (
                    "inconsistent_dir",
                    lambda z: z.writestr(
                        self._info("dir_without_slash", (stat.S_IFDIR | 0o755) << 16),
                        "",
                    ),
                ),
                ("duplicate", lambda z: (z.writestr("a.txt", "1"), z.writestr("a.txt", "2"))),
                ("collision", lambda z: (z.writestr("a", "1"), z.writestr("a/b", "2"))),
            ):
                with self.subTest(case=name):
                    arc = root / f"{name}.zip"
                    with zipfile.ZipFile(arc, "w") as z:
                        builder(z)
                    with self.assertRaises(ValueError) as err:
                        extract(arc, root / f"out_{name}")
                    self.assertIsNone(err.exception.__cause__)

            # Header size exceeds max_bytes even though actual payload is small.
            big_header = root / "big_header.zip"
            with zipfile.ZipFile(big_header, "w") as z:
                z.writestr("a.txt", "12345")
            _patch_zip_file_size(big_header, 100)
            with self.assertRaises(ValueError) as err:
                extract(big_header, root / "out_big_header", max_bytes=10)
            self.assertIsNone(err.exception.__cause__)

            # Directory entry with corrupt CRC must fail extraction and clean up staging.
            bad_dir_crc = root / "bad_dir_crc.zip"
            with zipfile.ZipFile(bad_dir_crc, "w") as z:
                z.writestr("d/", "payload")
            raw = bytearray(bad_dir_crc.read_bytes())
            c_idx = raw.index(b"PK\x01\x02")
            raw[c_idx + 16] ^= 0xFF
            l_idx = raw.index(b"PK\x03\x04")
            raw[l_idx + 14] ^= 0xFF
            bad_dir_crc.write_bytes(bytes(raw))
            with self.assertRaises(ValueError):
                extract(bad_dir_crc, root / "out_bad_dir_crc")
            self.assertEqual(list(root.glob(".extract-*")), [])

    @staticmethod
    def _info(filename, external_attr):
        info = zipfile.ZipInfo(filename)
        info.external_attr = external_attr
        return info
