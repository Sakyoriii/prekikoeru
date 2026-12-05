from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.core.scan import (  # noqa: E402
    archive_members,
    expand_inputs,
    find_archive_children,
    find_nested_archives,
    is_archive_candidate,
    is_confident_archive,
)


class ScanTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "inner.zip").write_bytes(b"x")
        (self.root / "split.7z.001").write_bytes(b"x")
        (self.root / "old.r00").write_bytes(b"x")
        (self.root / "note.txt").write_text("x")
        (self.root / "sub").mkdir()
        (self.root / "sub" / "deep.rar").write_bytes(b"x")

    def tearDown(self):
        self._tmp.cleanup()

    def test_candidate(self):
        self.assertTrue(is_archive_candidate(Path("a.zip")))
        self.assertTrue(is_archive_candidate(Path("a.7z.001")))
        self.assertTrue(is_archive_candidate(Path("a.r00")))
        self.assertTrue(is_archive_candidate(Path("a.txt")))
        self.assertFalse(is_archive_candidate(Path("a.epub"), blacklist=["epub"]))
        self.assertFalse(is_archive_candidate(Path("desktop.ini")))

    def test_bare_numeric_suffix_needs_magic(self):
        path = self.root / "0721.810"
        path.write_bytes(b"not an archive")
        self.assertFalse(is_confident_archive(path))
        self.assertFalse(is_archive_candidate(path, allow_unknown=False))
        # 带 7z 魔数的改名第一段仍要认出来
        path.write_bytes(b"7z\xbc\xaf\x27\x1c" + b"\x00" * 8)
        self.assertTrue(is_confident_archive(path))
        self.assertTrue(is_archive_candidate(path, allow_unknown=False))

    def test_renamed_volume_members_are_grouped_for_cleanup(self):
        folder = self.root / "pack"
        folder.mkdir()
        (folder / "rename.bat").write_text(
            "ren *.114514 *.7z.001\nren *.1919 *.7z.002\nren *.810 *.7z.003\n",
            encoding="ascii",
        )
        first = folder / "0721.114514"
        first.write_bytes(b"7z\xbc\xaf\x27\x1c" + b"\x00" * 8)
        (folder / "0721.1919").write_bytes(b"\x00" * 12)
        (folder / "0721.810").write_bytes(b"\x00" * 4)
        self.assertEqual(
            sorted(path.name for path in archive_members(first)),
            ["0721.114514", "0721.1919", "0721.810"],
        )
        self.assertTrue(is_confident_archive(first))
        self.assertFalse(is_confident_archive(folder / "0721.810"))

    def test_find_nested(self):
        names = sorted(p.name for p in find_nested_archives(self.root))
        self.assertEqual(
            names,
            ["deep.rar", "inner.zip", "note.txt", "old.r00", "split.7z.001"],
        )

    def test_parent_source_excluded(self):
        source = self.root / "inner.zip"
        names = [p.name for p in find_archive_children(self.root, source)]
        self.assertNotIn("inner.zip", names)
        self.assertIn("deep.rar", names)

    def test_standard_volume_set_submits_first_volume_only(self):
        (self.root / "movie.7z.001").write_bytes(b"7z\xbc\xaf\x27\x1c")
        (self.root / "movie.7z.002").write_bytes(b"part2")
        (self.root / "movie.7z.003").write_bytes(b"part3")
        names = [p.name for p in find_nested_archives(self.root)]
        self.assertIn("movie.7z.001", names)
        self.assertNotIn("movie.7z.002", names)
        self.assertNotIn("movie.7z.003", names)

    def test_obfuscated_split_submits_main_only(self):
        (self.root / "1919.701").write_bytes(b"PK\x07\x08")
        (self.root / "1919.702").write_bytes(b"part2")
        (self.root / "1919.7删z").write_bytes(b"part3")
        names = [p.name for p in find_nested_archives(self.root)]
        self.assertIn("1919.7删z", names)
        self.assertNotIn("1919.701", names)
        self.assertNotIn("1919.702", names)

    def test_sniffs_extensionless_archive(self):
        (self.root / "RJ01746667").write_bytes(b"7z\xbc\xaf\x27\x1c" + b"\x00" * 8)
        names = [p.name for p in find_nested_archives(self.root)]
        self.assertIn("RJ01746667", names)

    def test_merge_decision_by_work_code(self):
        self.assertTrue(is_archive_candidate(Path("unknown.bin")))
        self.assertTrue(is_archive_candidate(Path("track.wav")))
        self.assertFalse(is_archive_candidate(Path("book.epub"), blacklist=["epub"]))

    def test_archive_members_for_obfuscated_volumes(self):
        (self.root / "1919.701").write_bytes(b"PK\x07\x08")
        (self.root / "1919.702").write_bytes(b"x")
        main = self.root / "1919.7删z"
        main.write_bytes(b"x")
        members = {p.name for p in archive_members(main)}
        self.assertEqual(members, {"1919.7删z", "1919.701", "1919.702"})

    def test_expand_inputs_can_include_stego_extensions(self):
        (self.root / "hidden.mp4").write_bytes(b"not-archive")
        (self.root / "normal.zip").write_bytes(b"zip")
        default_names = {p.name for p in expand_inputs([str(self.root)])}
        self.assertIn("normal.zip", default_names)
        self.assertNotIn("hidden.mp4", default_names)
        ext_names = {
            p.name
            for p in expand_inputs([str(self.root)], extra_suffixes=["mp4"])
        }
        self.assertIn("hidden.mp4", ext_names)


if __name__ == "__main__":
    unittest.main()
