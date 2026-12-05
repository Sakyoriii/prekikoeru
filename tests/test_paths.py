from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.core.paths import same_volume, volume_root, writable_error  # noqa: E402


class VolumeTest(unittest.TestCase):
    def test_same_volume_for_subdirectories(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertTrue(same_volume(root, root / "a" / "b"))
            self.assertEqual(volume_root(root), volume_root(root / "not-created"))

    def test_different_drives_are_different_volumes(self):
        with tempfile.TemporaryDirectory() as tmp:
            drive = Path(tmp).drive.rstrip(":").upper() or "C"
            other = next((d for d in "CDEFGHI" if d != drive and Path(f"{d}:/").exists()), None)
            if other is None:
                self.skipTest("本机只有一个盘")
            self.assertFalse(same_volume(Path(tmp), Path(f"{other}:/")))


class WritableErrorTest(unittest.TestCase):
    def test_writable_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(writable_error(Path(tmp) / "not-created"))

    def test_file_instead_of_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            file_path = Path(tmp) / "file"
            file_path.write_text("x", encoding="utf-8")
            error = writable_error(file_path / "child")
            self.assertIsNotNone(error)


if __name__ == "__main__":
    unittest.main()
