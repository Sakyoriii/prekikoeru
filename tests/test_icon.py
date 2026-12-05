from __future__ import annotations

import os
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.infra.dlsite.icon import (  # noqa: E402
    IconError,
    clear_folder_icon,
    write_folder_icon,
)

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None


def make_png(size=(80, 40)) -> bytes:
    image = Image.new("RGB", size, (200, 30, 30))
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


@unittest.skipIf(Image is None, "Pillow 未安装")
class FolderIconTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.folder = Path(self._tmp.name) / "RJ123456"
        self.folder.mkdir()
        self.png = make_png()

    def test_writes_ico_and_desktop_ini_and_removes_jpg(self):
        result = write_folder_icon(
            self.folder,
            "RJ123456",
            "https://img.dlsite.jp/cover.jpg",
            fetch=lambda url: self.png,
            remove_jpg=True,
        )
        self.assertTrue(result.created)
        self.assertTrue(result.icon.exists())
        self.assertTrue(result.desktop_ini.exists())
        self.assertFalse((self.folder / "cover.jpg").exists())

        ini = result.desktop_ini.read_text(encoding="utf-8")
        self.assertIn("[.ShellClassInfo]", ini)
        self.assertIn('IconResource="@folder-icon-RJ123456.ico",0', ini)

        with Image.open(result.icon) as icon:
            self.assertEqual(icon.size[0], icon.size[1])

        if os.name == "nt":
            attributes = os.stat(result.icon).st_file_attributes
            self.assertTrue(attributes & 0x2)  # FILE_ATTRIBUTE_HIDDEN
            self.assertTrue(attributes & 0x4)  # FILE_ATTRIBUTE_SYSTEM
            ini_attributes = os.stat(result.desktop_ini).st_file_attributes
            self.assertTrue(ini_attributes & 0x2)

    def test_keeps_cover_when_remove_jpg_false(self):
        write_folder_icon(
            self.folder,
            "RJ123456",
            "https://img.dlsite.jp/cover.jpg",
            fetch=lambda url: self.png,
            remove_jpg=False,
        )
        self.assertTrue((self.folder / "cover.jpg").exists())

    def test_existing_icon_skips_download(self):
        icon_path = self.folder / "@folder-icon-RJ123456.ico"
        icon_path.write_bytes(b"already-here")

        def fetch(url):
            raise AssertionError("已有图标时不应下载封面")

        result = write_folder_icon(
            self.folder,
            "RJ123456",
            "https://img.dlsite.jp/cover.jpg",
            fetch=fetch,
        )
        self.assertFalse(result.created)
        self.assertEqual(icon_path.read_bytes(), b"already-here")

    def test_fetch_failure_raises_icon_error(self):
        def fetch(url):
            raise OSError("network down")

        with self.assertRaises(IconError):
            write_folder_icon(self.folder, "RJ123456", "https://x/cover.jpg", fetch=fetch)

    def test_missing_cover_url_raises(self):
        with self.assertRaises(IconError):
            write_folder_icon(self.folder, "RJ123456", "", fetch=lambda url: self.png)

    def test_clear_removes_icon_files(self):
        write_folder_icon(
            self.folder,
            "RJ123456",
            "https://img.dlsite.jp/cover.jpg",
            fetch=lambda url: self.png,
            remove_jpg=False,
        )
        clear_folder_icon(self.folder)
        self.assertFalse((self.folder / "desktop.ini").exists())
        self.assertFalse((self.folder / "cover.jpg").exists())
        self.assertEqual(list(self.folder.glob("@folder-icon-*.ico")), [])


if __name__ == "__main__":
    unittest.main()
