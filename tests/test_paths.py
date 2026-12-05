from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import prekikoeru.core.paths as paths_module  # noqa: E402
from prekikoeru.core.paths import (  # noqa: E402
    claim_and_move,
    claim_and_replace,
    same_volume,
    volume_root,
    writable_error,
)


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


class ClaimRetryTest(unittest.TestCase):
    def test_replace_retries_transient_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "attempt"
            source.mkdir()
            (source / "a.txt").write_text("x", encoding="utf-8")
            target = root / "final"
            real_replace = os.replace
            calls = {"count": 0}

            def flaky(src, dst):
                calls["count"] += 1
                if calls["count"] <= 2:
                    raise PermissionError(13, "Access denied", str(src))
                return real_replace(src, dst)

            with mock.patch.object(paths_module.os, "replace", side_effect=flaky):
                result = claim_and_replace(source, target)
            self.assertEqual(result, target)
            self.assertTrue((target / "a.txt").is_file())
            self.assertEqual(calls["count"], 3)

    def test_replace_does_not_retry_real_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "attempt"
            source.mkdir()
            target = root / "final"
            calls = {"count": 0}

            def missing(src, dst):
                calls["count"] += 1
                raise FileNotFoundError(2, "missing", str(src))

            with mock.patch.object(paths_module.os, "replace", side_effect=missing):
                with self.assertRaises(FileNotFoundError):
                    claim_and_replace(source, target)
            self.assertEqual(calls["count"], 1)


if __name__ == "__main__":
    unittest.main()
