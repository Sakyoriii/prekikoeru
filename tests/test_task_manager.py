from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.task_manager import TaskEvent, TaskManager  # noqa: E402
from prekikoeru.core.tasks import Task, TaskStatus  # noqa: E402
from prekikoeru.infra.sqlite.state import TaskStore  # noqa: E402


class TaskManagerTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = TaskStore(Path(self._tmp.name) / "state.db")
        self.events = []

    def tearDown(self):
        self._tmp.cleanup()

    def _manager(self, execute, max_workers=1):
        manager = TaskManager(
            self.store,
            execute,
            max_workers=max_workers,
            on_event=self.events.append,
        )
        manager.start()
        self.addCleanup(manager.shutdown)
        return manager

    def test_submit_and_done(self):
        calls = []

        def execute(task, cancel):
            calls.append(task.id)
            task.status = TaskStatus.DONE

        manager = self._manager(execute)
        task = manager.submit(Path("a.7z"))
        self.assertTrue(manager.wait_idle(timeout=2))
        self.assertEqual(calls, [task.id])
        loaded = self.store.get_task(task.id)
        self.assertEqual(loaded.status, TaskStatus.DONE)
        kinds = [e.kind for e in self.events if e.task.id == task.id]
        self.assertIn("queued", kinds)
        self.assertIn("started", kinds)
        self.assertIn("done", kinds)

    def test_needs_attention_is_terminal(self):
        def execute(task, cancel):
            task.status = TaskStatus.NEEDS_ATTENTION

        manager = self._manager(execute)
        task = manager.submit(Path("a.7z"))
        self.assertTrue(manager.wait_idle(timeout=2))
        self.assertEqual(self.store.get_task(task.id).status, TaskStatus.NEEDS_ATTENTION)
        kinds = [e.kind for e in self.events if e.task.id == task.id]
        self.assertIn("needs_attention", kinds)
        self.assertFalse(self.store.is_processed(Path("a.7z")))

    def test_skip_queued_task_never_executes(self):
        calls = []

        def execute(task, cancel):
            calls.append(task.id)

        manager = self._manager(execute)
        manager.shutdown()
        manager = TaskManager(self.store, execute)
        task = manager.submit(Path("a.7z"))
        self.assertTrue(manager.skip(task.id))
        self.assertEqual(self.store.get_task(task.id).status, TaskStatus.SKIPPED)
        manager.start()
        self.assertTrue(manager.wait_idle(timeout=2))
        self.assertEqual(calls, [])
        manager.shutdown()

    def test_retry_reuses_task_id_and_requeues(self):
        def execute(task, cancel):
            task.status = TaskStatus.DONE

        manager = self._manager(execute)
        task = manager.submit(Path("a.7z"))
        self.assertTrue(manager.wait_idle(timeout=2))
        stored = self.store.get_task(task.id)
        stored.status = TaskStatus.FAILED
        self.store.upsert_task(stored)

        self.assertTrue(manager.retry(task.id))
        kinds = [event.kind for event in self.events]
        self.assertIn("requeued", kinds)
        self.assertTrue(manager.wait_idle(timeout=2))
        self.assertEqual(self.store.get_task(task.id).status, TaskStatus.DONE)
        self.assertEqual(len(self.store.list_tasks()), 1)

    def test_pause_blocks_between_tasks_until_resume(self):
        calls = []

        def execute(task, cancel):
            calls.append(task.id)
            task.status = TaskStatus.DONE

        manager = TaskManager(self.store, execute, skip_processed=False)
        self.addCleanup(manager.shutdown)
        manager.pause()
        task = manager.submit(Path("a.7z"))
        manager.start()
        time.sleep(0.2)
        self.assertEqual(calls, [])
        self.assertTrue(manager.is_paused())

        manager.resume()
        self.assertTrue(manager.wait_idle(timeout=2))
        self.assertEqual(calls, [task.id])

    def test_requeue_and_discard_interrupted(self):
        first = Task(source=Path("a.7z"), status=TaskStatus.INTERRUPTED)
        second = Task(source=Path("b.7z"), status=TaskStatus.INTERRUPTED)
        for task in (first, second):
            self.store.upsert_task(task)

        manager = TaskManager(self.store, lambda task, cancel: None)
        self.addCleanup(manager.shutdown)
        requeued = manager.requeue_interrupted()
        self.assertEqual({task.id for task in requeued}, {first.id, second.id})
        self.assertEqual(self.store.get_task(first.id).status, TaskStatus.QUEUED)

        third = Task(source=Path("c.7z"), status=TaskStatus.INTERRUPTED)
        self.store.upsert_task(third)
        discarded = manager.discard_interrupted()
        self.assertEqual([task.id for task in discarded], [third.id])
        self.assertEqual(self.store.get_task(third.id).status, TaskStatus.SKIPPED)

    def test_remove_queued_before_start(self):
        calls = []

        def execute(task, cancel):
            calls.append(task.id)
            task.status = TaskStatus.DONE

        manager = TaskManager(self.store, execute, skip_processed=False)
        self.addCleanup(manager.shutdown)
        first = manager.submit(Path("a.7z"))
        second = manager.submit(Path("b.7z"))
        self.assertEqual(manager.remove_queued([first.id]), 1)
        manager.start()
        self.assertTrue(manager.wait_idle(timeout=2))
        self.assertEqual(calls, [second.id])

    def test_pause_after_worker_blocked_on_queue(self):
        calls = []

        def execute(task, cancel):
            calls.append(task.id)
            task.status = TaskStatus.DONE

        manager = TaskManager(self.store, execute, skip_processed=False)
        self.addCleanup(manager.shutdown)
        manager.start()
        time.sleep(0.1)  # worker 已经阻塞在 queue.get()
        manager.pause()
        task = manager.submit(Path("a.7z"))
        time.sleep(0.2)
        self.assertEqual(calls, [])
        manager.resume()
        self.assertTrue(manager.wait_idle(timeout=2))
        self.assertEqual(calls, [task.id])

    def test_is_idle_tracks_queue(self):
        def execute(task, cancel):
            task.status = TaskStatus.DONE

        manager = self._manager(execute)
        self.assertTrue(manager.is_idle())
        manager.submit(Path("a.7z"))
        self.assertTrue(manager.wait_idle(timeout=2))
        self.assertTrue(manager.is_idle())

    def test_needs_password_then_requeue_with_temp_password(self):
        runs = []

        def execute(task, cancel):
            runs.append((task.id, list(manager.temp_passwords.items)))
            if len(runs) == 1:
                task.status = TaskStatus.NEEDS_PASSWORD
            else:
                task.status = TaskStatus.DONE

        manager = self._manager(execute)
        task = manager.submit(Path("a.7z"))
        self.assertTrue(manager.wait_idle(timeout=2))
        self.assertEqual(self.store.get_task(task.id).status, TaskStatus.NEEDS_PASSWORD)

        requeued = manager.requeue_password_failed(["secret"])
        self.assertEqual([t.id for t in requeued], [task.id])
        self.assertTrue(manager.wait_idle(timeout=2))
        self.assertEqual(self.store.get_task(task.id).status, TaskStatus.DONE)
        self.assertEqual(manager.temp_passwords.items, ["secret"])
        self.assertEqual(self.store.load_temp_passwords(), ["secret"])
        self.assertEqual(len(runs), 2)
        self.assertEqual(runs[1][1], ["secret"])

    def test_cancel_queued(self):
        calls = []

        def execute(task, cancel):
            calls.append(task.id)
            task.status = TaskStatus.DONE

        manager = TaskManager(
            self.store,
            execute,
            on_event=self.events.append,
        )
        self.addCleanup(manager.shutdown)
        task = manager.submit(Path("a.7z"))
        self.assertTrue(manager.cancel(task.id))
        manager.start()
        self.assertTrue(manager.wait_idle(timeout=2))
        self.assertEqual(calls, [])
        self.assertEqual(self.store.get_task(task.id).status, TaskStatus.CANCELLED)

    def test_cancel_running(self):
        started = threading.Event()
        release = threading.Event()

        def execute(task, cancel):
            started.set()
            release.wait(timeout=2)
            task.status = TaskStatus.DONE

        manager = self._manager(execute)
        task = manager.submit(Path("a.7z"))
        self.assertTrue(started.wait(timeout=2))
        manager.cancel(task.id)
        release.set()
        self.assertTrue(manager.wait_idle(timeout=2))
        self.assertEqual(self.store.get_task(task.id).status, TaskStatus.CANCELLED)

    def test_execute_exception_marks_failed(self):
        def execute(task, cancel):
            raise RuntimeError("boom")

        manager = self._manager(execute)
        task = manager.submit(Path("a.7z"))
        self.assertTrue(manager.wait_idle(timeout=2))
        loaded = self.store.get_task(task.id)
        self.assertEqual(loaded.status, TaskStatus.FAILED)
        self.assertIsNotNone(loaded.error)
        self.assertIn("boom", loaded.error.message)

    def test_update_task_persists(self):
        def execute(task, cancel):
            task.status = TaskStatus.EXTRACTING
            manager.update_task(task)
            task.status = TaskStatus.DONE

        manager = self._manager(execute)
        task = manager.submit(Path("a.7z"))
        self.assertTrue(manager.wait_idle(timeout=2))
        self.assertEqual(self.store.get_task(task.id).status, TaskStatus.DONE)

    def test_processed_source_skipped(self):
        calls = []

        def execute(task, cancel):
            calls.append(task.id)
            task.status = TaskStatus.DONE

        source = Path(self._tmp.name) / "done.7z"
        source.write_bytes(b"x")
        self.store.mark_processed(source, 1, 1.0)
        manager = self._manager(execute)
        task = manager.submit(source)
        self.assertEqual(task.status, TaskStatus.SKIPPED)
        self.assertEqual(calls, [])
        self.assertEqual(self.store.get_task(task.id).status, TaskStatus.SKIPPED)

    def test_force_bypasses_processed_and_marks_again(self):
        calls = []

        def execute(task, cancel):
            calls.append(task.id)
            task.status = TaskStatus.DONE

        source = Path(self._tmp.name) / "again.7z"
        source.write_bytes(b"x")
        self.store.mark_processed(source, 1, 1.0)
        manager = self._manager(execute)
        task = manager.submit(source, force=True)
        self.assertTrue(manager.wait_idle(timeout=2))
        self.assertEqual(calls, [task.id])
        self.assertTrue(self.store.is_processed(source))


if __name__ == "__main__":
    unittest.main()
