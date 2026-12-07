from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.core.volumes import (  # noqa: E402
    analyze_volume_set,
    detect_renamed_volume_set,
)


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

    def test_far_apart_numeric_suffixes_are_not_a_family(self):
        # 0721.810 / 0721.1919 是改名文件，不是 1..1918 的分卷
        paths = self._touch("0721.810", "0721.1919")
        self.assertIsNone(analyze_volume_set(paths, paths[0]))
        self.assertIsNone(analyze_volume_set(paths, paths[1]))

    def test_dense_offset_family_is_still_numeric(self):
        paths = self._touch("arc.077", "arc.078", "arc.079")
        result = analyze_volume_set(paths, paths[0])
        self.assertIsNotNone(result)
        self.assertEqual(result.numbers, (77, 78, 79))
        self.assertEqual(result.entry_point.name, "arc.077")

    def test_renamed_family_from_bat(self):
        bat = self.dir / "rename.bat"
        bat.write_text(
            "ren *.114514 *.7z.001\n"
            "ren *.1919 *.7z.002\n"
            "ren *.810 *.7z.003\n"
            "ren *.0721 *.7z\n",
            encoding="ascii",
        )
        paths = self._touch("0721.114514", "0721.1919", "0721.810")
        files = [bat, *paths]
        plan = detect_renamed_volume_set(files, paths[0])
        self.assertIsNotNone(plan)
        self.assertEqual(plan.kind, "bat")
        self.assertEqual(plan.entry.name, "0721.114514")
        self.assertEqual(
            plan.canonical,
            ("0721.7z.001", "0721.7z.002", "0721.7z.003"),
        )

    def test_renamed_bat_requires_consecutive_volumes(self):
        bat = self.dir / "rename.bat"
        bat.write_text(
            "ren *.114514 *.7z.001\nren *.1919 *.7z.003\n",
            encoding="ascii",
        )
        paths = self._touch("0721.114514", "0721.1919")
        self.assertIsNone(detect_renamed_volume_set([bat, *paths], paths[0]))

    def test_renamed_family_from_magic_and_sizes(self):
        first = self.dir / "0721.114514"
        first.write_bytes(b"7z\xbc\xaf\x27\x1c" + b"\x00" * 42)
        second = self.dir / "0721.1919"
        second.write_bytes(b"\x00" * 48)
        third = self.dir / "0721.810"
        third.write_bytes(b"\x00" * 16)
        plan = detect_renamed_volume_set(
            [first, second, third], first, min_part_bytes=0
        )
        self.assertIsNotNone(plan)
        self.assertEqual(plan.kind, "magic")
        self.assertEqual(plan.members, (first, second, third))
        self.assertEqual(plan.canonical[0], "0721.7z.001")

    def test_renamed_family_refuses_ambiguous_middle_order(self):
        first = self.dir / "0721.114514"
        first.write_bytes(b"7z\xbc\xaf\x27\x1c" + b"\x00" * 42)
        (self.dir / "0721.1919").write_bytes(b"\x00" * 48)
        (self.dir / "0721.810").write_bytes(b"\x00" * 48)
        (self.dir / "0721.8100").write_bytes(b"\x00" * 8)
        files = [first, self.dir / "0721.1919", self.dir / "0721.810", self.dir / "0721.8100"]
        self.assertIsNone(detect_renamed_volume_set(files, first, min_part_bytes=0))

    def test_renamed_family_refuses_guess_when_sizes_do_not_fit(self):
        first = self.dir / "0721.114514"
        first.write_bytes(b"7z\xbc\xaf\x27\x1c" + b"\x00" * 40)
        (self.dir / "0721.1919").write_bytes(b"\x00" * 20)
        (self.dir / "0721.810").write_bytes(b"\x00" * 30)
        self.assertIsNone(
            detect_renamed_volume_set([first, self.dir / "0721.1919", self.dir / "0721.810"], first, min_part_bytes=0)
        )

    def test_known_volume_names_are_not_renamed_family(self):
        paths = self._touch("arc.7z.001", "arc.7z.002")
        self.assertIsNone(detect_renamed_volume_set(paths, paths[0]))

    def test_obfuscated_mixed_numeric_zip_volumes(self):
        parts = []
        for idx in range(1, 6):
            p = self.dir / f"1145141919810.z.{idx:03d}"
            p.write_bytes((b"PK\x03\x04" if idx == 1 else b"\x00\x00\x00\x00") + b"a" * 60)
            parts.append(p)
        last = self.dir / "1145141919810.z i p.006"
        last.write_bytes(b"b" * 32)
        parts.append(last)

        for target in (parts[0], parts[2], last):
            plan = detect_renamed_volume_set(parts, target)
            self.assertIsNotNone(plan)
            self.assertEqual(plan.kind, "obfuscated_numeric")
            self.assertEqual(plan.entry, parts[0])
            self.assertEqual(plan.members, tuple(parts))
            self.assertEqual(
                plan.canonical,
                tuple(f"1145141919810.zip.{i:03d}" for i in range(1, 7)),
            )

    def test_obfuscated_mixed_canonical_and_spaced_zip(self):
        first = self.dir / "arc.zip.001"
        first.write_bytes(b"PK\x03\x04" + b"x" * 60)
        second = self.dir / "arc.z i p.002"
        second.write_bytes(b"y" * 20)
        plan = detect_renamed_volume_set([first, second], first)
        self.assertIsNotNone(plan)
        self.assertEqual(plan.canonical, ("arc.zip.001", "arc.zip.002"))

    def test_obfuscated_numeric_rejects_duplicate_volume_numbers(self):
        p1 = self.dir / "arc.z.001"
        p1.write_bytes(b"PK\x03\x04" + b"x" * 60)
        p1b = self.dir / "arc.7z.001"
        p1b.write_bytes(b"7z\xbc\xaf\x27\x1c" + b"x" * 58)
        p2 = self.dir / "arc.z i p.002"
        p2.write_bytes(b"y" * 20)
        self.assertIsNone(detect_renamed_volume_set([p1, p1b, p2], p1))

    def test_bare_numeric_split_is_not_materialized(self):
        first = self.dir / "arc.001"
        first.write_bytes(b"PK\x03\x04" + b"x" * 60)
        second = self.dir / "arc.002"
        second.write_bytes(b"y" * 20)
        self.assertIsNone(detect_renamed_volume_set([first, second], first))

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
