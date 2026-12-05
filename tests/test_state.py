from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.core.tasks import Stage, Task, TaskStatus  # noqa: E402
from prekikoeru.infra.sqlite.state import TaskStore  # noqa: E402


class TaskStoreTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = TaskStore(Path(self._tmp.name) / "state.db")

    def tearDown(self):
        self._tmp.cleanup()

    def test_task_roundtrip(self):
        task = Task(source=Path("a.7z"), name="a.7z")
        task.status = TaskStatus.EXTRACTING
        task.stage = None
        task.attempts = 2
        self.store.upsert_task(task)
        loaded = self.store.get_task(task.id)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.source, Path("a.7z"))
        self.assertEqual(loaded.status, TaskStatus.EXTRACTING)
        self.assertEqual(loaded.attempts, 2)

        task.status = TaskStatus.DONE
        self.store.upsert_task(task)
        self.assertEqual(self.store.list_tasks(TaskStatus.DONE)[0].id, task.id)

    def test_rj_override_and_candidates_roundtrip(self):
        task = Task(
            source=Path("origin"),
            name="origin",
            rj_override="RJ123456",
            rj_candidates=["RJ111111", "RJ222222"],
        )
        self.store.upsert_task(task)
        loaded = self.store.get_task(task.id)
        self.assertEqual(loaded.rj_override, "RJ123456")
        self.assertEqual(loaded.rj_candidates, ["RJ111111", "RJ222222"])

    def test_unfinished(self):
        done = Task(source=Path("done"))
        done.status = TaskStatus.DONE
        self.store.upsert_task(done)
        waiting = Task(source=Path("waiting"))
        waiting.status = TaskStatus.NEEDS_PASSWORD
        self.store.upsert_task(waiting)
        self.assertEqual([t.id for t in self.store.list_unfinished()], [waiting.id])

    def test_mark_interrupted_keeps_parked_states(self):
        queued = Task(source=Path("queued.7z"), status=TaskStatus.QUEUED)
        running = Task(source=Path("running.7z"), status=TaskStatus.EXTRACTING, stage=Stage.EXTRACT)
        pending = Task(source=Path("pending.7z"), status=TaskStatus.NEEDS_PASSWORD)
        attention = Task(source=Path("attention.7z"), status=TaskStatus.NEEDS_ATTENTION)
        for task in (queued, running, pending, attention):
            self.store.upsert_task(task)

        marked = self.store.mark_interrupted()
        self.assertEqual({task.id for task in marked}, {queued.id, running.id})
        for task in marked:
            self.assertEqual(task.status, TaskStatus.INTERRUPTED)
            self.assertEqual(task.error.code, "PK-0003")
        self.assertEqual(self.store.get_task(pending.id).status, TaskStatus.NEEDS_PASSWORD)
        self.assertEqual(self.store.get_task(attention.id).status, TaskStatus.NEEDS_ATTENTION)
        self.assertEqual(self.store.mark_interrupted(), [])

    def test_processed(self):
        path = Path(self._tmp.name) / "x.7z"
        path.write_bytes(b"x")
        self.assertFalse(self.store.is_processed(path))
        self.store.mark_processed(path, 1, 123.0)
        self.assertTrue(self.store.is_processed(path))
        self.assertTrue(self.store.is_processed(path.resolve()))

    def test_temp_passwords(self):
        self.store.save_temp_passwords(["a", "b"])
        self.assertEqual(self.store.load_temp_passwords(), ["a", "b"])
        self.store.save_temp_passwords(["c"])
        self.assertEqual(self.store.load_temp_passwords(), ["c"])
        self.store.clear_temp_passwords()
        self.assertEqual(self.store.load_temp_passwords(), [])


if __name__ == "__main__":
    unittest.main()
