from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.core.config import RenamingConfig  # noqa: E402
from prekikoeru.core.rename import build_new_name  # noqa: E402


class BuildNameTest(unittest.TestCase):
    def test_basic(self):
        config = RenamingConfig()
        name = build_new_name(
            {
                "rjcode": "RJ123456",
                "maker_name": "maker",
                "work_name": "work",
                "cvs": ["cv1", "cv2"],
            },
            config,
        )
        self.assertEqual(name, "[RJ123456][maker] work (CV cv1 cv2)")

    def test_date_format(self):
        config = RenamingConfig(template="{rjcode} {release_date:%y%m%d}")
        name = build_new_name(
            {"rjcode": "RJ1", "release_date": "2025-03-04"},
            config,
        )
        self.assertEqual(name, "RJ1 250304")

    def test_plain_release_date_uses_config_date_format(self):
        config = RenamingConfig(template="{rjcode} {release_date}", date_format="%Y%m%d")
        name = build_new_name({"rjcode": "RJ1", "release_date": "2025-03-04"}, config)
        self.assertEqual(name, "RJ1 20250304")

    def test_tags_order_replace_and_limit(self):
        config = RenamingConfig(
            template="{rjcode} {tags}",
            tags_order=["A", ["B", "BB"]],
            tags_max=2,
        )
        name = build_new_name(
            {"rjcode": "RJ1", "tags": ["C", "B", "A"]},
            config,
        )
        self.assertEqual(name, "RJ1 A BB")

    def test_exclude_bracketed_promo(self):
        config = RenamingConfig(template="{work_name}")
        name = build_new_name(
            {"work_name": "【特価】作品【KU100】"},
            config,
        )
        self.assertEqual(name, "作品")

    def test_illegal_chars_removed(self):
        config = RenamingConfig(template="{work_name}")
        name = build_new_name(
            {"work_name": 'a/b:c*?"<>|'},
            config,
        )
        self.assertEqual(name, "abc")

    def test_empty_falls_back_to_rjcode(self):
        config = RenamingConfig(template="{work_name}")
        name = build_new_name({"rjcode": "RJ9", "work_name": "【特価】"}, config)
        self.assertEqual(name, "RJ9")

    def test_unknown_template_raises(self):
        config = RenamingConfig(template="{nope}")
        with self.assertRaises(Exception):
            build_new_name({"rjcode": "RJ1"}, config)


if __name__ == "__main__":
    unittest.main()
