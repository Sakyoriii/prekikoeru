from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.task_manager import TaskManager  # noqa: E402
from prekikoeru.core.paths import claim_unique_path, release_claim  # noqa: E402
from prekikoeru.core.postprocess import merge_tree  # noqa: E402
from prekikoeru.core.tasks import Task, TaskStatus  # noqa: E402
from prekikoeru.engine.service import EngineService  # noqa: E402
from prekikoeru.infra.sqlite.state import TaskStore  # noqa: E402


class ClaimUniquePathTest(unittest.TestCase):
    def test_concurrent_claims_are_distinct(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "output"
            base.mkdir()
            results = []
            lock = threading.Lock()
            barrier = threading.Barrier(32)

            def worker():
                barrier.wait()
                claimed = claim_unique_path(base / "same")
                with lock:
                    results.append(claimed)

            threads = [threading.Thread(target=worker) for _ in range(32)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

            self.assertEqual(len(results), 32)
            self.assertEqual(len({str(item) for item in results}), 32)
            for item in results:
                self.assertRegex(item.name, r"^same( \(\d+\))?$")
                release_claim(item)

    def test_release_allows_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "out"
            first = claim_unique_path(target)
            self.assertEqual(first, target)
            release_claim(first)
            second = claim_unique_path(target)
            self.assertEqual(second, target)
            release_claim(second)


class MergeTreeConcurrencyTest(unittest.TestCase):
    def test_parallel_merges_do_not_nest_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "merged"
            sources = []
            for index in range(8):
                source = root / f"source-{index}"
                source.mkdir()
                (source / "same.txt").write_text(f"payload-{index}", encoding="utf-8")
                sources.append(source)

            errors = []
            barrier = threading.Barrier(len(sources))

            def worker(source: Path):
                try:
                    barrier.wait()
                    merge_tree(source, target)
                except BaseException as err:  # noqa: BLE001 - 汇总后断言
                    errors.append(err)

            threads = [threading.Thread(target=worker, args=(source,)) for source in sources]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

            self.assertEqual(errors, [])
            files = [path for path in target.rglob("*") if path.is_file()]
            self.assertEqual(len(files), 8)
            self.assertTrue(all(path.parent == target for path in files))
            self.assertEqual(
                {path.read_text(encoding="utf-8") for path in files},
                {f"payload-{index}" for index in range(8)},
            )


class SubmitAtomicityTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = TaskStore(Path(self._tmp.name) / "state.db")

    def test_same_source_submitted_concurrently_creates_one_task(self):
        manager = TaskManager(
            self.store,
            lambda task, cancel: None,
            max_workers=2,
            skip_processed=False,
        )
        source = Path(self._tmp.name) / "a.7z"
        barrier = threading.Barrier(16)
        tasks = []
        lock = threading.Lock()

        def worker():
            barrier.wait()
            task = manager.submit(source)
            with lock:
                tasks.append(task)

        threads = [threading.Thread(target=worker) for _ in range(16)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(len(tasks), 16)
        self.assertEqual(len({task.id for task in tasks}), 1)
        self.assertEqual(len(self.store.list_tasks()), 1)


class SessionSnapshotTest(unittest.TestCase):
    def test_session_survives_concurrent_task_inserts(self):
        store = SimpleNamespace(list_unfinished=lambda: [], list_tasks=lambda: [])
        runtime = SimpleNamespace(
            store=store,
            manager=SimpleNamespace(is_paused=lambda: False),
        )
        service = EngineService(runtime)
        stop = threading.Event()
        errors = []

        def writer():
            index = 0
            while not stop.is_set():
                task = Task(source=Path(f"a{index}.7z"), status=TaskStatus.QUEUED)
                service.handle_event(
                    SimpleNamespace(kind="queued", task=task, message="", data={})
                )
                index += 1

        def reader():
            try:
                while not stop.is_set():
                    service.session()
            except BaseException as err:  # noqa: BLE001 - 断言到主线程
                errors.append(err)
                stop.set()

        threads = [threading.Thread(target=writer), threading.Thread(target=reader)]
        for thread in threads:
            thread.start()
        time.sleep(0.3)
        stop.set()
        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])


class ShutdownCancelsInflightTest(unittest.TestCase):
    def test_shutdown_signals_cancel_before_join(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(Path(tmp) / "state.db")
            started = threading.Event()
            stopped = threading.Event()

            def execute(task, cancel):
                started.set()
                cancel.wait(10)
                stopped.set()

            manager = TaskManager(store, execute, max_workers=2)
            manager.start()
            try:
                manager.submit(Path(tmp) / "a.7z")
                self.assertTrue(started.wait(3))
                begin = time.monotonic()
                manager.shutdown()
                elapsed = time.monotonic() - begin
            finally:
                manager.shutdown()

            self.assertTrue(stopped.is_set())
            self.assertLess(elapsed, 5.0)


class DefaultsTest(unittest.TestCase):
    def test_task_manager_default_workers_is_two(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(Path(tmp) / "state.db")
            manager = TaskManager(store, lambda task, cancel: None)
            self.assertEqual(manager.max_workers, 2)


if __name__ == "__main__":
    unittest.main()
