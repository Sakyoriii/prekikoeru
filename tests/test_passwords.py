from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.core.passwords import (  # noqa: E402
    PasswordContext,
    PasswordEntry,
    PasswordLibrary,
    TemporaryPasswordStore,
    archive_stem,
    extract_rj,
)


class TemporaryStoreTest(unittest.TestCase):
    def test_newest_first_and_dedupe(self):
        store = TemporaryPasswordStore(["a", "b"])
        store.add_many(["c", "a", "", "  "])
        self.assertEqual(store.items, ["c", "a", "b"])

    def test_input_order_is_try_order(self):
        store = TemporaryPasswordStore(["old"])
        store.add_many(["first", "second"])
        self.assertEqual(store.items, ["first", "second", "old"])

    def test_remove_clear(self):
        store = TemporaryPasswordStore(["a", "b"])
        self.assertTrue(store.remove("a"))
        self.assertEqual(store.items, ["b"])
        store.clear()
        self.assertEqual(store.items, [])


class CandidateTest(unittest.TestCase):
    def test_explicit_empty_store_is_kept(self):
        temp = TemporaryPasswordStore()
        context = PasswordContext(temp=temp)
        self.assertIs(context.temp, temp)

    def test_order_temp_auto_library(self):
        temp = TemporaryPasswordStore(["temp1", "temp2"])
        library = PasswordLibrary(
            [
                PasswordEntry(secret="lib1", hits=10),
                PasswordEntry(secret="lib2", hits=1),
            ]
        )
        context = PasswordContext(temp=temp, library=library)
        candidates = context.candidates(
            archive_name="arc.7z.001",
            task_name="RJ111111",
            parent_name="RJ222222",
            inner_names=["RJ333333_a.txt", "readme.txt"],
        )
        self.assertEqual(
            [c.value for c in candidates],
            ["temp1", "temp2", "RJ111111", "RJ222222", "RJ333333", "arc.7z", "lib1", "lib2"],
        )
        self.assertEqual(candidates[0].source, "temp")
        self.assertEqual(candidates[2].source, "auto")
        self.assertEqual(candidates[-1].source, "library")

    def test_inner_rj_only_when_unique(self):
        context = PasswordContext()
        candidates = context.candidates(
            archive_name="x.zip",
            inner_names=["RJ111111_a", "RJ222222_b"],
        )
        values = [c.value for c in candidates]
        self.assertNotIn("RJ111111", values)
        self.assertNotIn("RJ222222", values)

    def test_disabled_library_entry_excluded(self):
        library = PasswordLibrary([PasswordEntry(secret="old", enabled=False)])
        context = PasswordContext(library=library)
        candidates = context.candidates(archive_name="x.zip")
        self.assertNotIn("old", [c.value for c in candidates])
        self.assertEqual([c.source for c in candidates], ["auto"])

    def test_library_ranking_decay(self):
        old = PasswordEntry(secret="old", hits=10, last_hit_at=datetime.now() - timedelta(days=100))
        new = PasswordEntry(secret="new", hits=1, last_hit_at=datetime.now())
        library = PasswordLibrary([old, new], decay=0.5)
        self.assertEqual([e.secret for e in library.ranked()], ["new", "old"])

    def test_record_hit_only_for_library_candidate(self):
        library = PasswordLibrary([PasswordEntry(secret="lib")])
        context = PasswordContext(library=library)
        candidate = next(c for c in context.candidates(archive_name="x.zip") if c.source == "library")
        context.record_success(candidate)
        self.assertEqual(library.find("lib").hits, 1)


class LibraryPersistenceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_json_roundtrip(self):
        library = PasswordLibrary()
        entry = library.add("secret", tags=["tag"], note="n")
        entry.hits = 3
        entry.last_hit_at = datetime(2025, 1, 2, 3, 4, 5)
        path = self.dir / "passwords.json"
        library.save(path)
        loaded = PasswordLibrary.load(path)
        self.assertEqual(len(loaded.entries), 1)
        self.assertEqual(loaded.entries[0].secret, "secret")
        self.assertEqual(loaded.entries[0].hits, 3)
        self.assertEqual(loaded.entries[0].tags, ["tag"])
        self.assertEqual(loaded.entries[0].last_hit_at, datetime(2025, 1, 2, 3, 4, 5))

    def test_legacy_text(self):
        text = "a\t2025-01-01\t2\t2025-02-01\nb\nc\t2024-01-01\t1\t\n"
        library = PasswordLibrary.from_legacy_text(text)
        self.assertEqual([e.secret for e in library.entries], ["a", "b", "c"])
        self.assertEqual(library.find("a").hits, 2)
        self.assertEqual(library.find("a").last_hit_at, datetime(2025, 2, 1))
        self.assertEqual(library.find("b").hits, 0)

    def test_duplicate_add_returns_existing(self):
        library = PasswordLibrary()
        first = library.add("x")
        second = library.add("x")
        self.assertIs(first, second)
        self.assertEqual(len(library.entries), 1)

    def test_remove(self):
        library = PasswordLibrary([PasswordEntry(secret="x")])
        self.assertTrue(library.remove("x"))
        self.assertFalse(library.remove("x"))


class TextHelpersTest(unittest.TestCase):
    def test_extract_rj(self):
        self.assertEqual(extract_rj("foo RJ123456 bar"), "RJ123456")
        self.assertEqual(extract_rj("rj12345678"), "RJ12345678")
        self.assertIsNone(extract_rj("no code"))

    def test_extract_rj_with_trailing_digits(self):
        """RJ + 正确号 + 一串尾巴数字：取前 8 位，别整个放弃。"""
        self.assertEqual(extract_rj("RJ0174144212124124"), "RJ01741442")
        self.assertEqual(extract_rj("F:/Download/RJ0174144212124124.7z"), "RJ01741442")
        self.assertEqual(extract_rj("RJ123456789"), "RJ12345678")

    def test_archive_stem(self):
        self.assertEqual(archive_stem("a.7z.001"), "a.7z")
        self.assertEqual(archive_stem("a.zip.002"), "a.zip")
        self.assertEqual(archive_stem("a.part01.rar"), "a.part01.rar")


if __name__ == "__main__":
    unittest.main()
