from __future__ import annotations

import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.pipeline import Pipeline  # noqa: E402
from prekikoeru.app.stages.extract import ExtractionFailed  # noqa: E402
from prekikoeru.core.config import default_config  # noqa: E402
from prekikoeru.core.models import ArchiveEntry, ArchiveInfo  # noqa: E402
from prekikoeru.core.tasks import Task, TaskStatus  # noqa: E402
from prekikoeru.infra.sevenzip.adapter import ExtractResult, PreparedArchive  # noqa: E402
from prekikoeru.infra.sevenzip.errors import PK_DISK_FULL, classify_exit  # noqa: E402


class FakeSevenZip:
    def __init__(self, info):
        self.info = info
        self.extract_calls = 0

    def prepare(self, archive, password=None, **kwargs):
        return PreparedArchive(path=Path(archive), info=self.info)

    def extract(self, archive, dest, **kwargs):
        self.extract_calls += 1
        selected = kwargs.get("entries")
        if selected is None:
            selected = [entry.path for entry in self.info.files]
        for path in selected:
            target = Path(dest) / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"x")
        return ExtractResult(0, Path(dest))


def make_pipeline(tmp: Path, info: ArchiveInfo, sevenzip=None) -> Pipeline:
    config = default_config()
    config.paths.output = str(tmp / "out")
    config.paths.recycle = str(tmp / "recycle")
    config.deletion.mode = "keep"
    config.filters.pre = []
    config.filters.post = []
    config.renaming.make_icon = False
    return Pipeline(sevenzip or FakeSevenZip(info), config, task_workers=2)


class OutputSpaceGuardTest(unittest.TestCase):
    def test_check_passes_and_records_operation(self):
        with tempfile.TemporaryDirectory() as tmp:
            info = ArchiveInfo(entries=[ArchiveEntry(path="a.bin", size=5 * 1024**3)])
            pipeline = make_pipeline(Path(tmp), info)
            task = Task(source=Path("a.7z"))
            with mock.patch(
                "prekikoeru.app.pipeline.shutil.disk_usage",
                return_value=SimpleNamespace(free=10 * 1024**3),
            ):
                free = pipeline._check_output_space(task, 5 * 1024**3)
            self.assertEqual(free, 10 * 1024**3)
            self.assertTrue(any(op.get("op") == "space_check" for op in task.operations))

    def test_insufficient_space_raises_pk_1301(self):
        with tempfile.TemporaryDirectory() as tmp:
            info = ArchiveInfo(entries=[ArchiveEntry(path="a.bin", size=5 * 1024**3)])
            pipeline = make_pipeline(Path(tmp), info)
            task = Task(source=Path("a.7z"))
            with mock.patch(
                "prekikoeru.app.pipeline.shutil.disk_usage",
                return_value=SimpleNamespace(free=1 * 1024**3),
            ):
                with self.assertRaises(ExtractionFailed) as ctx:
                    pipeline._check_output_space(task, 5 * 1024**3)
            self.assertEqual(ctx.exception.code, PK_DISK_FULL)
            self.assertIn("磁盘空间不足", ctx.exception.message)

    def test_large_tasks_serialize(self):
        with tempfile.TemporaryDirectory() as tmp:
            info = ArchiveInfo(entries=[ArchiveEntry(path="a.bin", size=5 * 1024**3)])
            pipeline = make_pipeline(Path(tmp), info)
            first_entered = threading.Event()
            release_first = threading.Event()
            second_entered = threading.Event()

            def first():
                with pipeline._output_space_guard(
                    Task(source=Path("a.7z")), info.files, threading.Event()
                ):
                    first_entered.set()
                    release_first.wait(3)

            def second():
                with pipeline._output_space_guard(
                    Task(source=Path("b.7z")), info.files, threading.Event()
                ):
                    second_entered.set()

            with mock.patch(
                "prekikoeru.app.pipeline.shutil.disk_usage",
                return_value=SimpleNamespace(free=6 * 1024**3),
            ):
                one = threading.Thread(target=first)
                two = threading.Thread(target=second)
                one.start()
                self.assertTrue(first_entered.wait(2))
                two.start()
                self.assertFalse(second_entered.wait(0.2))
                release_first.set()
                self.assertTrue(second_entered.wait(2))
                one.join(timeout=3)
                two.join(timeout=3)

    def test_small_task_not_blocked_by_large(self):
        with tempfile.TemporaryDirectory() as tmp:
            big = ArchiveInfo(entries=[ArchiveEntry(path="big.bin", size=5 * 1024**3)])
            small = ArchiveInfo(entries=[ArchiveEntry(path="small.bin", size=1 * 1024**3)])
            pipeline = make_pipeline(Path(tmp), big)
            small_entered = threading.Event()

            def run_small():
                with pipeline._output_space_guard(
                    Task(source=Path("small.7z")), small.files, threading.Event()
                ):
                    small_entered.set()

            with mock.patch(
                "prekikoeru.app.pipeline.shutil.disk_usage",
                return_value=SimpleNamespace(free=6 * 1024**3),
            ):
                with pipeline._output_space_guard(
                    Task(source=Path("big.7z")), big.files, threading.Event()
                ):
                    thread = threading.Thread(target=run_small)
                    thread.start()
                    self.assertTrue(small_entered.wait(2))
                    thread.join(timeout=3)


class PipelineDiskSpaceTest(unittest.TestCase):
    def test_disk_full_fails_before_extract(self):
        with tempfile.TemporaryDirectory() as tmp:
            info = ArchiveInfo(
                path=Path("a.zip"),
                format="zip",
                entries=[ArchiveEntry(path="a.bin", size=5 * 1024**3)],
            )
            fake = FakeSevenZip(info)
            pipeline = make_pipeline(Path(tmp), info, fake)
            task = Task(source=Path("a.zip"))
            with mock.patch(
                "prekikoeru.app.pipeline.shutil.disk_usage",
                return_value=SimpleNamespace(free=1 * 1024**3),
            ):
                pipeline.run(task, threading.Event())
            self.assertEqual(task.status, TaskStatus.FAILED)
            self.assertEqual(task.error.code, PK_DISK_FULL)
            self.assertIn("磁盘空间不足", task.error.message)
            self.assertEqual(fake.extract_calls, 0)


class PipelineEncodingRepairTest(unittest.TestCase):
    def test_extracted_mojibake_names_repaired(self):
        with tempfile.TemporaryDirectory() as tmp:
            info = ArchiveInfo(
                path=Path("a.zip"),
                format="zip",
                entries=[ArchiveEntry(path="偍傑偗.txt", size=1)],
            )
            pipeline = make_pipeline(Path(tmp), info)
            task = Task(source=Path("a.zip"))
            pipeline.run(task, threading.Event())

            self.assertEqual(task.status, TaskStatus.DONE)
            self.assertTrue((Path(task.output_root) / "おまけ.txt").is_file())
            self.assertTrue(
                any(op.get("op") == "fix_encoding" for op in task.operations)
            )


class SevenZipDiskFullTest(unittest.TestCase):
    def test_7z_not_enough_space_maps_to_pk_1301(self):
        error = classify_exit(2, "ERROR: There is not enough space on the disk.")
        self.assertIsNotNone(error)
        self.assertEqual(error.code, PK_DISK_FULL)


if __name__ == "__main__":
    unittest.main()
