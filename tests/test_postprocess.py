from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.core.config import FilterRule, default_config  # noqa: E402
from prekikoeru.core.models import ArchiveEntry  # noqa: E402
from prekikoeru.core.postprocess import (  # noqa: E402
    PostProcessError,
    apply_filter,
    format_name,
    insert_rj,
    pre_filter_entries,
    rename_folder,
    unnest,
)


class PostProcessTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "work"
        self.root.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def test_unnest_single_chain(self):
        target = self.root / "a" / "b" / "c"
        target.mkdir(parents=True)
        (target / "file.txt").write_text("x")
        result = unnest(self.root)
        self.assertEqual(result, self.root)
        self.assertTrue((self.root / "file.txt").exists())
        self.assertFalse((self.root / "a").exists())

    def test_unnest_stops_with_multiple_dirs(self):
        (self.root / "a").mkdir()
        (self.root / "b").mkdir()
        self.assertEqual(unnest(self.root), self.root)
        self.assertTrue((self.root / "a").exists())

    def test_insert_rj(self):
        renamed = insert_rj(self.root, "RJ123456")
        self.assertEqual(renamed.name, "work-RJ123456")
        self.assertEqual(insert_rj(renamed, "RJ123456"), renamed)

    def test_insert_rj_collision(self):
        (self.root.parent / "work-RJ123456").mkdir()
        renamed = insert_rj(self.root, "RJ123456")
        self.assertEqual(renamed.name, "work-RJ123456 (2)")

    def test_rename_folder(self):
        renamed = rename_folder(self.root, "new name")
        self.assertEqual(renamed.name, "new name")
        self.assertEqual(rename_folder(renamed, "new name"), renamed)

    def test_format_name(self):
        text = format_name(
            "[{rjcode}][{maker_name}] {work_name} {cv_list}",
            {
                "rjcode": "RJ123456",
                "maker_name": "maker",
                "work_name": "work",
                "cvs": ["cv1", "cv2"],
            },
            cv_left="(CV ",
            cv_right=")",
        )
        self.assertEqual(text, "[RJ123456][maker] work (CV cv1 cv2)")

    def test_format_name_unknown(self):
        with self.assertRaises(Exception):
            format_name("{nope}", {})


class FilterTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.root = base / "out"
        self.recycle = base / "recycle"
        self.root.mkdir()
        (self.root / "keep.txt").write_text("keep")
        (self.root / "SE").mkdir()
        (self.root / "SE" / "no_se.wav").write_text("x")
        (self.root / "dir" / "FULL").mkdir(parents=True)
        (self.root / "dir" / "FULL" / "long.wav").write_text("x")
        (self.root / "dir" / "keep.txt").write_text("keep")

    def tearDown(self):
        self._tmp.cleanup()

    def test_filter_moves_to_recycle_and_keeps_relative_path(self):
        hits = apply_filter(
            self.root,
            [FilterRule(pattern=r"\.wav$"), FilterRule(pattern="FULL")],
            recycle_root=self.recycle,
        )
        self.assertEqual(len(hits), 2)
        self.assertTrue((self.root / "keep.txt").exists())
        self.assertFalse((self.root / "SE" / "no_se.wav").exists())
        self.assertFalse((self.root / "dir" / "FULL").exists())
        self.assertTrue((self.recycle / "SE" / "no_se.wav").exists())
        self.assertTrue((self.recycle / "dir" / "FULL" / "long.wav").exists())

    def test_filter_dirs_false(self):
        hits = apply_filter(
            self.root,
            [FilterRule(pattern="FULL")],
            filter_dirs=False,
            recycle_root=self.recycle,
        )
        self.assertEqual(len(hits), 1)
        self.assertTrue((self.root / "dir" / "FULL").exists())
        self.assertFalse((self.root / "dir" / "FULL" / "long.wav").exists())

    def test_filter_relative_not_absolute(self):
        # root 自己叫 FULL 时，规则不应命中所有文件
        full_root = Path(self._tmp.name) / "FULL"
        full_root.mkdir()
        (full_root / "keep.txt").write_text("x")
        hits = apply_filter(full_root, [FilterRule(pattern="FULL")], recycle_root=self.recycle)
        self.assertEqual(hits, [])
        self.assertTrue((full_root / "keep.txt").exists())

    def test_filter_match_name(self):
        (self.root / "keep.txt").write_text("x")
        hits = apply_filter(
            self.root,
            [FilterRule(pattern=r"^keep\.txt$")],
            filter_dirs=False,
            recycle_root=self.recycle,
            match="name",
        )
        self.assertEqual(len(hits), 2)
        self.assertFalse((self.root / "keep.txt").exists())
        self.assertFalse((self.root / "dir" / "keep.txt").exists())

    def test_refuse_outside_root(self):
        outside = Path(self._tmp.name) / "outside.txt"
        outside.write_text("x")
        from prekikoeru.core.postprocess import _delete

        with self.assertRaises(PostProcessError):
            _delete(outside, self.root, self.recycle, True)

    def test_default_rules_keep_macos_metadata_out(self):
        """默认规则要拦住 __MACOSX/.DS_Store/._*，同时不误伤正常音频和图片。"""
        entries = [
            ArchiveEntry("55/00 本編/01〜導入.wav", size=1),
            ArchiveEntry("55/02 購入特典/01-表紙.png", size=1),
            ArchiveEntry("55/.DS_Store", size=6148),
            ArchiveEntry("55/__MACOSX", is_dir=True),
            ArchiveEntry("55/__MACOSX/55/._01-表紙.png", size=212),
            ArchiveEntry("55/__MACOSX/55/02/._.DS_Store", size=120),
        ]
        kept = pre_filter_entries(entries, default_config().filters.pre)
        self.assertEqual(
            [entry.path for entry in kept],
            ["55/00 本編/01〜導入.wav", "55/02 購入特典/01-表紙.png"],
        )


if __name__ == "__main__":
    unittest.main()
