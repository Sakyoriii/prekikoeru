from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.core.volumes import analyze_volume_set  # noqa: E402


class VolumeSetTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _touch(self, *names):
        paths = []
        for name in names:
            path = self.dir / name
            path.write_bytes(b"x")
            paths.append(path)
        return paths

    def test_numeric_complete(self):
        paths = self._touch("arc.7z.001", "arc.7z.002", "arc.7z.003")
        result = analyze_volume_set(paths, paths[0])
        self.assertIsNotNone(result)
        self.assertEqual(result.kind, "numeric")
        self.assertEqual(result.family, "arc.7z")
        self.assertEqual(result.entry_point.name, "arc.7z.001")
        self.assertEqual(result.numbers, (1, 2, 3))
        self.assertTrue(result.complete)

    def test_numeric_missing_middle(self):
        paths = self._touch("arc.001", "arc.003")
        result = analyze_volume_set(paths, paths[0])
        self.assertEqual(result.missing, (2,))
        self.assertFalse(result.complete)

    def test_numeric_missing_first(self):
        paths = self._touch("arc.002", "arc.003")
        result = analyze_volume_set(paths, paths[0])
        self.assertEqual(result.entry_point.name, "arc.002")
        self.assertEqual(result.missing, (1,))

    def test_missing_prefix_marks_offset_numbering(self):
        paths = self._touch("RJ01749222.77")
        result = analyze_volume_set(paths, paths[0])
        self.assertEqual(result.kind, "numeric")
        self.assertEqual(result.numbers, (77,))
        self.assertTrue(result.missing_is_prefix)

    def test_internal_gap_is_not_prefix(self):
        paths = self._touch("arc.001", "arc.003")
        result = analyze_volume_set(paths, paths[0])
        self.assertEqual(result.missing, (2,))
        self.assertFalse(result.missing_is_prefix)

    def test_complete_set_is_not_prefix(self):
        paths = self._touch("arc.7z.001", "arc.7z.002")
        result = analyze_volume_set(paths, paths[0])
        self.assertFalse(result.missing_is_prefix)

    def test_numeric_two_and_four_digits(self):
        paths = self._touch("a.01", "a.02")
        result = analyze_volume_set(paths, paths[0])
        self.assertEqual(result.numbers, (1, 2))

        paths = self._touch("b.0001", "b.0002")
        result = analyze_volume_set(paths, paths[0])
        self.assertEqual(result.numbers, (1, 2))

    def test_split_zip_001(self):
        paths = self._touch("arc.zip.001", "arc.zip.002")
        result = analyze_volume_set(paths, paths[0])
        self.assertEqual(result.kind, "numeric")
        self.assertEqual(result.family, "arc.zip")
        self.assertEqual(result.entry_point.name, "arc.zip.001")

    def test_legacy_zip(self):
        paths = self._touch("arc.z01", "arc.z02", "arc.zip")
        result = analyze_volume_set(paths, paths[2])
        self.assertEqual(result.kind, "zip_legacy")
        self.assertEqual(result.entry_point.name, "arc.zip")
        self.assertEqual(result.numbers, (1, 2))
        self.assertTrue(result.complete)

    def test_legacy_zip_without_final_zip(self):
        paths = self._touch("arc.z01", "arc.z02")
        result = analyze_volume_set(paths, paths[0])
        self.assertEqual(result.kind, "zip_legacy")
        self.assertIn("missing final", result.note)

    def test_rar_part(self):
        paths = self._touch("arc.part01.rar", "arc.part02.rar")
        result = analyze_volume_set(paths, paths[0])
        self.assertEqual(result.kind, "rar")
        self.assertEqual(result.entry_point.name, "arc.part01.rar")
        self.assertTrue(result.complete)

    def test_rar_part_from_second(self):
        paths = self._touch("arc.part01.rar", "arc.part02.rar")
        result = analyze_volume_set(paths, paths[1])
        self.assertEqual(result.entry_point.name, "arc.part01.rar")

    def test_rar_missing_part(self):
        paths = self._touch("arc.part01.rar", "arc.part03.rar")
        result = analyze_volume_set(paths, paths[0])
        self.assertEqual(result.missing, (2,))

    def test_old_rar(self):
        paths = self._touch("arc.rar", "arc.r00", "arc.r01")
        result = analyze_volume_set(paths, paths[0])
        self.assertEqual(result.kind, "rar_old")
        self.assertEqual(result.entry_point.name, "arc.rar")
        self.assertEqual(result.numbers, (0, 1, 2))

    def test_unrelated(self):
        paths = self._touch("note.txt", "photo.jpg")
        self.assertIsNone(analyze_volume_set(paths, paths[0]))


if __name__ == "__main__":
    unittest.main()
