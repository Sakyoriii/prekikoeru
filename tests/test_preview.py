from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.core.config import RenamingConfig  # noqa: E402
from prekikoeru.core.preview import (  # noqa: E402
    filter_error,
    match_filter,
    preview_rename,
)


class PreviewRenameTest(unittest.TestCase):
    def test_default_template(self):
        name, error = preview_rename(RenamingConfig())
        self.assertIsNone(error)
        self.assertIn("RJ123456", name)
        self.assertIn("サンプル作品", name)
        self.assertNotIn("特価", name)

    def test_template_error(self):
        name, error = preview_rename(RenamingConfig(template="{nope}"))
        self.assertIsNone(name)
        self.assertIn("模板变量不存在", error)

    def test_custom_metadata(self):
        config = RenamingConfig(template="{rjcode}-{maker_name}", exclude_bracketed=False)
        name, error = preview_rename(config, {"rjcode": "RJ1", "maker_name": "M"})
        self.assertEqual((name, error), ("RJ1-M", None))


class FilterPreviewTest(unittest.TestCase):
    def test_valid_and_invalid(self):
        self.assertIsNone(filter_error(r"\.wav$"))
        self.assertIn("正则无效", filter_error("("))

    def test_match_relative_path(self):
        self.assertTrue(match_filter(r"\.wav$", "sub/track.wav"))
        self.assertFalse(match_filter(r"\.wav$", "sub/track.mp3"))
        self.assertTrue(match_filter(r"^sub/", "sub/track.mp3"))
        self.assertFalse(match_filter("(", "sub/track.wav"))


if __name__ == "__main__":
    unittest.main()
