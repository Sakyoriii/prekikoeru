from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.infra.sevenzip.listing import SltParseError, parse_slt  # noqa: E402


NORMAL_ZIP = """\
7-Zip 24.09 (x64) : Copyright (c) 1999-2024 Igor Pavlov : 2024-11-29

Scanning the drive for archives:
1 file, 149 bytes (1 KiB)

Listing archive: test.zip

--
Path = test.zip
Type = zip
Physical Size = 149

----------
Path = a.txt
Folder = -
Size = 5
Packed Size = 5
Modified = 2026-11-01 16:52:33.4380352
Attributes = A
Encrypted = -
CRC = 3610A686
Method = Store

----------
Path = sub/
Folder = +
Size = 0
Packed Size = 0
Attributes = D
Encrypted = -
"""

SPLIT_7Z = """\
--
Path = split.7z.001
Type = Split
Physical Size = 2048
Volumes = 3
Total Physical Size = 5114
----
Path = split.7z
Size = 5114
--
Path = split.7z
Type = 7z
Physical Size = 5114
Headers Size = 114
Method = Copy
Solid = -
Blocks = 1

----------
Path = x.bin
Size = 5000
Packed Size = 5000
Modified = 2026-11-01 16:52:37
Attributes = A
CRC = CC57D062
Encrypted = -
Method = Copy
Block = 0

----------
Path = secret.bin
Size = 100
Packed Size = 90
Attributes = A
CRC = 00000001
Encrypted = +
Method = 7zAES
Block = 1
"""

SOLID_SPLIT = SPLIT_7Z.replace("Solid = -", "Solid = +")


class ParseSltTest(unittest.TestCase):
    def test_normal_zip(self):
        info = parse_slt(NORMAL_ZIP, archive_path=Path("test.zip"))
        self.assertEqual(info.format, "zip")
        self.assertFalse(info.is_split)
        self.assertEqual([e.path for e in info.entries], ["a.txt", "sub/"])
        self.assertEqual(info.entries[0].size, 5)
        self.assertFalse(info.entries[0].is_dir)
        self.assertTrue(info.entries[1].is_dir)
        self.assertEqual(info.total_size, 5)

    def test_split_7z(self):
        info = parse_slt(SPLIT_7Z, archive_path=Path("split.7z.001"))
        self.assertTrue(info.is_split)
        self.assertEqual(info.format, "7z")
        self.assertEqual(info.volume_count, 3)
        self.assertFalse(info.solid)
        self.assertEqual([e.path for e in info.entries], ["x.bin", "secret.bin"])
        self.assertEqual(info.files[0].size, 5000)
        self.assertTrue(info.files[1].encrypted)

    def test_solid(self):
        info = parse_slt(SOLID_SPLIT)
        self.assertTrue(info.solid)
        self.assertEqual(info.format, "7z")

    def test_archive_method_and_blocks(self):
        info = parse_slt(SPLIT_7Z)
        self.assertEqual(info.method, "Copy")
        self.assertEqual(info.blocks, 1)

    def test_multi_block_lzma2(self):
        text = """\\
--
Path = multi.7z
Type = 7z
Physical Size = 436
Headers Size = 163
Method = LZMA2:17
Solid = -
Blocks = 3

----------
Path = f1.txt
Size = 100000
Packed Size = 100000
Attributes = A
Encrypted = -
Method = LZMA2:17
Block = 0
"""
        info = parse_slt(text)
        self.assertEqual(info.method, "LZMA2:17")
        self.assertEqual(info.blocks, 3)
        self.assertFalse(info.solid)

    def test_smallest_encrypted_file(self):
        info = parse_slt(SPLIT_7Z)
        smallest = info.smallest_encrypted_file()
        self.assertIsNotNone(smallest)
        self.assertEqual(smallest.path, "secret.bin")

    def test_path_with_equals(self):
        text = NORMAL_ZIP.replace("Path = a.txt", "Path = a = b.txt")
        info = parse_slt(text)
        self.assertEqual(info.entries[0].path, "a = b.txt")

    def test_windows_separator_normalized(self):
        text = NORMAL_ZIP.replace("Path = a.txt", "Path = dir\\a.txt")
        info = parse_slt(text)
        self.assertEqual(info.entries[0].path, "dir/a.txt")
        self.assertEqual(info.entries[0].name, "a.txt")

    def test_empty_archive(self):
        text = """\
--
Path = empty.zip
Type = zip
Physical Size = 22
"""
        info = parse_slt(text)
        self.assertEqual(info.format, "zip")
        self.assertEqual(info.entries, [])
        self.assertEqual(info.total_size, 0)

    def test_duplicate_entries_deduped(self):
        text = NORMAL_ZIP + """
----------
Path = a.txt
Size = 5
Attributes = A
Encrypted = -
"""
        info = parse_slt(text)
        self.assertEqual([e.path for e in info.entries], ["a.txt", "sub/"])

    def test_no_blocks(self):
        with self.assertRaises(SltParseError):
            parse_slt("not a 7z listing")

    def test_entries_separated_by_blank_lines(self):
        # 真实 7z 24.09 的 -slt 不再给每个条目加 ----------，只用空行分隔。
        text = """\
--
Path = multi.zip
Type = zip
Physical Size = 2048

----------
Path = a.txt
Folder = -
Size = 5
Attributes = A
Encrypted = -

Path = b.wav
Folder = -
Size = 2000
Attributes = A
Encrypted = -
"""
        info = parse_slt(text)
        self.assertEqual([e.path for e in info.entries], ["a.txt", "b.wav"])
        self.assertEqual(info.total_size, 2005)

    def test_stego_stream_entries(self):
        # 7z -t# 对 mp4 隐写包列出的是 1 / 2.zip 流，Type 字段也存在。
        text = """\
--
Path = hidden.mp4
Type = #

----------
Path = 1
Size = 100012
Modified = 
Type = 
Comment = 
Offset = 0
Unpack Size = 

Path = 2.zip
Size = 119
Modified = 
Type = zip
Comment = 
Offset = 100012
Unpack Size = 11
"""
        info = parse_slt(text)
        self.assertEqual([e.path for e in info.entries], ["1", "2.zip"])
        self.assertEqual(info.entries[1].size, 119)


if __name__ == "__main__":
    unittest.main()
