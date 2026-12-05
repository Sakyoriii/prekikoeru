from __future__ import annotations

import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.stages.extract import (  # noqa: E402
    ExtractStage,
    ExtractionCancelled,
    ExtractionFailed,
    PasswordRequired,
)
from prekikoeru.core.models import ArchiveEntry, ArchiveInfo  # noqa: E402
from prekikoeru.core.passwords import PasswordContext, TemporaryPasswordStore  # noqa: E402
from prekikoeru.infra.sevenzip.adapter import ExtractResult, PreparedArchive  # noqa: E402
from prekikoeru.infra.sevenzip.errors import (  # noqa: E402
    PK_CORRUPT,
    PasswordRejected,
    SevenZipCancelled,
    SevenZipFailed,
)
from prekikoeru.infra.sevenzip.progress import ExtractProgress  # noqa: E402


class FakeSevenZip:
    def __init__(
        self,
        info: ArchiveInfo,
        *,
        good_password: str = "good",
        corrupt: bool = False,
        wrong_size: bool = False,
        fail_password: bool = False,
    ):
        self.info = info
        self.good_password = good_password
        self.corrupt = corrupt
        self.wrong_size = wrong_size
        self.fail_password = fail_password
        self.calls = []

    def extract(self, archive, dest, **kwargs):
        self.calls.append({"archive": Path(archive), "dest": Path(dest), **kwargs})
        if kwargs.get("cancel") is not None and kwargs["cancel"].is_set():
            raise SevenZipFailed("PK-1901", "cancelled")
        password = kwargs.get("password")
        if kwargs.get("password_attempt") and self.info.encrypted:
            if self.fail_password or password != self.good_password:
                raise PasswordRejected("PK-1102", "wrong password")
        if self.corrupt:
            raise SevenZipFailed(PK_CORRUPT, "bad archive")
        selected = kwargs.get("entries")
        if selected is None:
            selected = [entry.path for entry in self.info.files]
        callback = kwargs.get("on_progress")
        if callback is not None:
            callback(ExtractProgress(percent=50))
        for path in selected:
            target = Path(dest) / path.replace("/", "/")
            target.parent.mkdir(parents=True, exist_ok=True)
            entry = next((e for e in self.info.files if e.path == path), None)
            size = entry.size if entry else 0
            if self.wrong_size and entry is not None:
                size += 1
            target.write_bytes(b"x" * size)
        if callback is not None:
            callback(ExtractProgress(percent=100))
        return ExtractResult(returncode=0, dest=Path(dest))


def make_info(*entries, encrypted=False, solid=False):
    return ArchiveInfo(
        path=Path("arc.7z"),
        format="7z",
        solid=solid,
        entries=[
            ArchiveEntry(
                path=path,
                size=size,
                encrypted=ent if enc is None else enc,
            )
            for path, size, enc in entries
        ],
    )


class ExtractStageTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "out"
        self.root.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def _stage(self, info, **kwargs):
        fake = FakeSevenZip(info, **kwargs)
        return fake, ExtractStage(fake, self.root, max_parallel=1)

    def test_unencrypted_full_extract(self):
        info = make_info(("a.txt", 3, False), ("dir/b.txt", 4, False))
        fake, stage = self._stage(info)
        prepared = PreparedArchive(path=Path("arc.7z"), info=info)
        outcome = stage.run(prepared, "task1")
        self.assertEqual(outcome.output_dir.name, "arc")
        self.assertIsNone(outcome.password)
        self.assertEqual((outcome.output_dir / "a.txt").stat().st_size, 3)
        self.assertEqual((outcome.output_dir / "dir" / "b.txt").stat().st_size, 4)
        self.assertEqual(len(fake.calls), 1)
        self.assertIsNone(fake.calls[0]["entries"])
        self.assertFalse(any(p.name.startswith(".task1.attempt") for p in self.root.iterdir()))

    def test_encrypted_test_then_rest(self):
        info = make_info(("big.bin", 10, True), ("small.bin", 2, True), ("other.bin", 3, True))
        fake, stage = self._stage(info)
        context = PasswordContext(temp=TemporaryPasswordStore(["bad", "good"]))
        prepared = PreparedArchive(path=Path("arc.7z"), info=info)
        outcome = stage.run(prepared, "task2", password_context=context)
        self.assertEqual(outcome.password, "good")
        self.assertEqual(outcome.attempts, 2)
        self.assertEqual(len(fake.calls), 3)
        self.assertEqual(fake.calls[0]["entries"], ["small.bin"])
        self.assertEqual(fake.calls[1]["entries"], ["small.bin"])
        self.assertEqual(set(fake.calls[2]["entries"]), {"big.bin", "other.bin"})
        self.assertTrue((outcome.output_dir / "small.bin").exists())
        self.assertFalse(any(p.name.startswith(".task2.attempt") for p in self.root.iterdir()))

    def test_all_candidates_fail(self):
        info = make_info(("a.bin", 2, True))
        fake, stage = self._stage(info)
        context = PasswordContext(temp=TemporaryPasswordStore(["bad1", "bad2"]))
        prepared = PreparedArchive(path=Path("arc.7z"), info=info)
        with self.assertRaises(PasswordRequired) as ctx:
            stage.run(prepared, "task3", password_context=context)
        self.assertEqual(ctx.exception.tried, 3)
        self.assertEqual(len(fake.calls), 3)
        self.assertFalse(any(p.name.startswith(".task3.attempt") for p in self.root.iterdir()))

    def test_corrupt_archive(self):
        info = make_info(("a.bin", 2, False))
        fake, stage = self._stage(info, corrupt=True)
        prepared = PreparedArchive(path=Path("arc.7z"), info=info)
        with self.assertRaises(ExtractionFailed) as ctx:
            stage.run(prepared, "task4")
        self.assertEqual(ctx.exception.code, PK_CORRUPT)

    def test_unique_output_name(self):
        (self.root / "arc").mkdir()
        info = make_info(("a.txt", 1, False))
        fake, stage = self._stage(info)
        prepared = PreparedArchive(path=Path("arc.7z"), info=info)
        outcome = stage.run(prepared, "task5")
        self.assertEqual(outcome.output_dir.name, "arc (2)")

    def test_size_mismatch_fails(self):
        info = make_info(("a.txt", 5, False))
        fake, stage = self._stage(info, wrong_size=True)
        prepared = PreparedArchive(path=Path("arc.7z"), info=info)
        with self.assertRaises(ExtractionFailed) as ctx:
            stage.run(prepared, "task6")
        self.assertIn("大小不符", ctx.exception.message)

    def test_solid_extracts_whole_archive_per_candidate(self):
        info = make_info(("a.bin", 2, True), ("b.bin", 3, True), solid=True)
        fake, stage = self._stage(info)
        context = PasswordContext(temp=TemporaryPasswordStore(["bad", "good"]))
        prepared = PreparedArchive(path=Path("arc.7z"), info=info)
        outcome = stage.run(prepared, "task7", password_context=context)
        self.assertEqual(outcome.password, "good")
        self.assertEqual(len(fake.calls), 2)
        self.assertIsNone(fake.calls[0]["entries"])
        self.assertIsNone(fake.calls[1]["entries"])

    def test_parallel_progress_is_byte_weighted(self):
        info = make_info(
            ("a.bin", 100, True),
            ("b.bin", 200, True),
            ("c.bin", 300, True),
        )
        fake = FakeSevenZip(info)
        stage = ExtractStage(fake, self.root, max_parallel=2)
        context = PasswordContext(temp=TemporaryPasswordStore(["good"]))
        prepared = PreparedArchive(path=Path("arc.7z"), info=info)
        progresses = []
        outcome = stage.run(
            prepared,
            "task9",
            password_context=context,
            on_progress=progresses.append,
        )
        self.assertEqual(outcome.password, "good")
        self.assertTrue(progresses)
        self.assertEqual(max(item.percent for item in progresses), 100)
        self.assertTrue(all(0 <= item.percent <= 100 for item in progresses))

    def test_prefiltered_entries_are_not_extracted(self):
        info = make_info(("drop.txt", 3, False), ("keep.wav", 4, False))
        fake, stage = self._stage(info)
        prepared = PreparedArchive(path=Path("arc.7z"), info=info)
        outcome = stage.run(prepared, "pre1", files=[info.files[1]])
        self.assertEqual(fake.calls[0]["entries"], ["keep.wav"])
        self.assertFalse((outcome.output_dir / "drop.txt").exists())
        self.assertTrue((outcome.output_dir / "keep.wav").exists())

    def test_all_entries_prefiltered_makes_empty_output(self):
        info = make_info(("drop.txt", 3, False))
        fake, stage = self._stage(info)
        prepared = PreparedArchive(path=Path("arc.7z"), info=info)
        outcome = stage.run(prepared, "pre2", files=[])
        self.assertEqual(fake.calls, [])
        self.assertEqual(list(outcome.output_dir.iterdir()), [])

    def test_unencrypted_parallel_extracts_each_entry(self):
        info = make_info(("a.wav", 10, False), ("b.wav", 12, False))
        fake = FakeSevenZip(info)
        stage = ExtractStage(fake, self.root, max_parallel=2)
        prepared = PreparedArchive(path=Path("arc.7z"), info=info)
        outcome = stage.run(prepared, "par1")
        self.assertEqual(len(fake.calls), 2)
        self.assertTrue(all(len(call["entries"]) == 1 for call in fake.calls))
        self.assertTrue((outcome.output_dir / "a.wav").exists())
        self.assertTrue((outcome.output_dir / "b.wav").exists())

    def test_stego_extracts_inner_zip_stream_only(self):
        info = make_info(("1", 200000, False), ("2.zip", 149, False))
        fake = FakeSevenZip(info)
        stage = ExtractStage(fake, self.root, max_parallel=2)
        prepared = PreparedArchive(path=Path("hidden.mp4"), info=info, force_type=True)
        outcome = stage.run(prepared, "stego1")
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(fake.calls[0]["entries"], ["2.zip"])
        self.assertTrue(fake.calls[0]["force_type"])
        self.assertTrue((outcome.output_dir / "2.zip").exists())
        self.assertFalse((outcome.output_dir / "1").exists())

    def test_cancel_before_start(self):
        info = make_info(("a.bin", 2, True))
        fake, stage = self._stage(info)
        cancel = threading.Event()
        cancel.set()
        prepared = PreparedArchive(path=Path("arc.7z"), info=info)
        with self.assertRaises(ExtractionCancelled):
            stage.run(prepared, "task8", cancel=cancel)
        self.assertEqual(fake.calls, [])

    def test_parallel_extract_aborts_remaining_entries_on_first_failure(self):
        import time

        entries = [(f"track_{idx:02d}.wav", 16, False) for idx in range(20)]
        info = make_info(*entries)

        class FailFirstSevenZip(FakeSevenZip):
            def extract(self, archive, dest, **kwargs):
                selected = list(kwargs.get("entries") or [])
                self.calls.append({"entries": selected})
                cancel_tok = kwargs.get("cancel")
                if "track_00.wav" in selected:
                    time.sleep(0.01)
                    raise SevenZipFailed(PK_CORRUPT, "bad first track")
                # 模拟在途兄弟进程因止损信号抛 SevenZipCancelled，验证不会盖掉 PK_CORRUPT
                for _ in range(10):
                    if cancel_tok is not None and cancel_tok.is_set():
                        raise SevenZipCancelled("PK-1901", "sibling aborted")
                    time.sleep(0.01)
                return ExtractResult(returncode=0, dest=Path(dest))

        fake = FailFirstSevenZip(info)
        stage = ExtractStage(fake, self.root, max_parallel=2)
        prepared = PreparedArchive(path=Path("arc.zip"), info=info)
        with self.assertRaises(ExtractionFailed) as ctx:
            stage.run(prepared, "par-abort")
        self.assertEqual(ctx.exception.code, PK_CORRUPT)
        self.assertIn("track_00.wav", ctx.exception.message)
        self.assertLess(len(fake.calls), 5)


if __name__ == "__main__":
    unittest.main()
