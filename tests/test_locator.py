from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.infra.sevenzip.locator import (  # noqa: E402
    find_7z,
    get_version,
    parse_version,
)


class LocatorTest(unittest.TestCase):
    def test_parse_version(self):
        text = "7-Zip 24.09 (x64) : Copyright (c) 1999-2024 Igor Pavlov"
        self.assertEqual(parse_version(text), "24.09")
        self.assertIsNone(parse_version("no version here"))

    def test_missing_explicit_path(self):
        self.assertIsNone(get_version(Path("definitely-not-7z.exe")))

    def test_find_installed(self):
        install = find_7z()
        if install is None:
            self.skipTest("7-Zip not installed on this machine")
        self.assertTrue(install.path.is_file())
        if install.version is None:
            self.skipTest("7z i unavailable in this environment (pipe permission?)")
        self.assertRegex(install.version, r"^\d+\.\d+$")

    def test_explicit_file(self):
        install = find_7z()
        if install is None:
            self.skipTest("7-Zip not installed on this machine")
        explicit = find_7z(install.path)
        self.assertIsNotNone(explicit)
        self.assertEqual(explicit.path, install.path)

    def test_explicit_directory(self):
        install = find_7z()
        if install is None:
            self.skipTest("7-Zip not installed on this machine")
        explicit = find_7z(install.path.parent)
        self.assertIsNotNone(explicit)
        self.assertEqual(explicit.path, install.path)


if __name__ == "__main__":
    unittest.main()
