from __future__ import annotations

import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.runtime import Runtime, prepare_paths  # noqa: E402
from prekikoeru.core.config import default_config, save_config  # noqa: E402
from prekikoeru.core.models import ArchiveEntry, ArchiveInfo  # noqa: E402
from prekikoeru.core.tasks import Task, TaskStatus  # noqa: E402
from prekikoeru.infra.sevenzip.adapter import ExtractResult, PreparedArchive  # noqa: E402
from prekikoeru.infra.sevenzip.errors import PasswordRejected, SevenZipFailed  # noqa: E402


class FakeSevenZip:
    def __init__(self, info, *, header_encrypted=False, good="good"):
        self.info = info
        self.header_encrypted = header_encrypted
        self.good = good
        self.prepare_calls = []

    def prepare(self, archive, password=None, **kwargs):
        self.prepare_calls.append(password)
        if self.header_encrypted and password != self.good:
            raise PasswordRejected("PK-1102", "wrong password")
        return PreparedArchive(path=Path(archive), info=self.info)

    def list(self, archive, password=None, **kwargs):
        raise SevenZipFailed("PK-1101", "not an archive")

    def extract(self, archive, dest, **kwargs):
        if self.header_encrypted and kwargs.get("password") != self.good:
            raise PasswordRejected("PK-1102", "wrong password")
        selected = kwargs.get("entries")
        if selected is None:
            selected = [entry.path for entry in self.info.files]
        for path in selected:
            target = Path(dest) / path
            target.parent.mkdir(parents=True, exist_ok=True)
            entry = next((e for e in self.info.files if e.path == path), None)
            target.write_bytes(b"x" * (entry.size if entry else 0))
        return ExtractResult(0, Path(dest))


def make_info(*entries, encrypted=False):
    normalized = []
    for item in entries:
        path, size = item[0], item[1]
        enc = item[2] if len(item) > 2 else encrypted
        normalized.append(ArchiveEntry(path=path, size=size, encrypted=enc))
    return ArchiveInfo(path=Path("a.7z"), format="7z", entries=normalized)


class RuntimeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "data"
        self.out = Path(self._tmp.name) / "out"
        self.out.mkdir()
        self.config_file = self.root / "config.yaml"
        config = default_config()
        config.paths.output = str(self.out)
        config.paths.recycle = str(Path(self._tmp.name) / "recycle")
        save_config(config, self.config_file)

    def _runtime(self, sevenzip, **kwargs):
        runtime = Runtime.create(
            root=self.root,
            config_path=self.config_file,
            sevenzip=sevenzip,
            **kwargs,
        )
        self.addCleanup(runtime.close)
        return runtime

    def test_runs_pipeline_with_fake_sevenzip(self):
        fake = FakeSevenZip(make_info(("a.txt", 3)))
        runtime = self._runtime(fake)
        task = runtime.manager.submit(Path("a.7z"))
        runtime.manager.start()
        self.assertTrue(runtime.manager.wait_idle(timeout=5))

        self.assertEqual(task.status, TaskStatus.NEEDS_ATTENTION)
        self.assertEqual(task.error.code, "PK-2003")
        self.assertTrue((self.out / "a" / "a.txt").exists())
        self.assertTrue(runtime.paths.state.exists())
        self.assertTrue(runtime.paths.cache.exists())

    def test_v21_scheduler_wiring(self):
        fake = FakeSevenZip(make_info(("a.txt", 3)))
        runtime = self._runtime(fake)
        self.assertEqual(runtime.manager.max_workers, 2)
        self.assertEqual(runtime.limiter.limit, 6)
        self.assertEqual(runtime.gate.st_limit, 2)
        self.assertEqual(runtime.gate.io_limit, 2)
        self.assertIs(runtime.pipeline.limiter, runtime.limiter)
        self.assertIs(runtime.pipeline.gate, runtime.gate)

    def test_temp_passwords_shared_with_pipeline(self):
        fake = FakeSevenZip(make_info(("secret.bin", 4, True), encrypted=True), header_encrypted=True)
        runtime = self._runtime(fake)
        self.assertEqual(runtime.add_passwords(["bad", "good"]), 2)

        task = runtime.manager.submit(Path("a.7z"))
        runtime.manager.start()
        self.assertTrue(runtime.manager.wait_idle(timeout=5))

        self.assertEqual(task.status, TaskStatus.NEEDS_ATTENTION)
        self.assertEqual(task.error.code, "PK-2003")
        self.assertEqual(task.password, "good")
        self.assertIn("good", fake.prepare_calls)
        self.assertEqual(runtime.store.load_temp_passwords(), ["bad", "good"])

    def test_need_sevenzip_false_skips_pipeline(self):
        runtime = Runtime.create(
            root=self.root,
            config_path=self.config_file,
            need_sevenzip=False,
        )
        self.addCleanup(runtime.close)
        self.assertIsNone(runtime.pipeline)
        self.assertIsNone(runtime.manager)
        self.assertIsNotNone(runtime.rename_stage)

    def test_detect_interrupted_can_be_disabled(self):
        from prekikoeru.infra.sqlite.state import TaskStore

        store = TaskStore(Path(self.root) / "state.db")
        task = Task(source=Path("a.7z"), status=TaskStatus.EXTRACTING)
        store.upsert_task(task)

        runtime = Runtime.create(
            root=self.root,
            config_path=self.config_file,
            need_sevenzip=False,
            detect_interrupted=False,
        )
        self.assertEqual(runtime.interrupted, [])
        self.assertEqual(runtime.store.get_task(task.id).status, TaskStatus.EXTRACTING)
        runtime.close()

        runtime = Runtime.create(
            root=self.root,
            config_path=self.config_file,
            need_sevenzip=False,
            detect_interrupted=True,
        )
        self.addCleanup(runtime.close)
        self.assertEqual(len(runtime.interrupted), 1)
        self.assertEqual(runtime.store.get_task(task.id).status, TaskStatus.INTERRUPTED)

    def test_relative_config_paths_resolved(self):
        from prekikoeru.core.config import default_config, save_config

        config = default_config()
        config.paths.output = "relative-output"
        config.paths.recycle = "relative-recycle"
        save_config(config, self.config_file)
        runtime = Runtime.create(
            root=self.root,
            config_path=self.config_file,
            need_sevenzip=False,
        )
        self.addCleanup(runtime.close)
        self.assertTrue(Path(runtime.config.paths.output).is_absolute())
        self.assertTrue(Path(runtime.config.paths.recycle).is_absolute())

    def test_close_persists_password_library(self):
        runtime = self._runtime(FakeSevenZip(make_info(("a.txt", 1))))
        runtime.library.add("from-library")
        runtime.close()
        self.assertTrue(runtime.paths.passwords.exists())
        self.assertIn("from-library", runtime.paths.passwords.read_text(encoding="utf-8"))


class PathFallbackTest(unittest.TestCase):
    def test_explicit_root_has_no_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths, fallback = prepare_paths(Path(tmp) / "data", False)
            self.assertIsNone(fallback)
            self.assertTrue(paths.root.exists())

    def test_unwritable_default_falls_back(self):
        from types import SimpleNamespace
        from unittest import mock

        failed = SimpleNamespace(root=Path("C:/blocked"), ensure=lambda: (_ for _ in ()).throw(PermissionError("denied")))
        ok_paths = SimpleNamespace(root=Path("C:/fallback"), ensure=lambda: ok_paths)
        with mock.patch(
            "prekikoeru.app.runtime.app_paths",
            side_effect=[failed, ok_paths],
        ):
            paths, fallback = prepare_paths(None, False)
        self.assertIs(paths, ok_paths)
        self.assertEqual(fallback[0], Path("C:/blocked"))
        self.assertIn("denied", fallback[2])


if __name__ == "__main__":
    unittest.main()
