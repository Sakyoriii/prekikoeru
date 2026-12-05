from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from prekikoeru.app.task_manager import TaskManager
    from prekikoeru.core.config import default_config
    from prekikoeru.core.tasks import Stage, TaskStatus
    from prekikoeru.infra.sqlite.state import TaskStore
    from prekikoeru.ui.main_window import EventBridge, MainWindow

    HAVE_QT = True
except ImportError:  # pragma: no cover - 无 PySide6 的环境
    HAVE_QT = False


class FakeRuntime:
    def __init__(self, manager, output_dir):
        self.manager = manager
        self.output_dir = Path(output_dir)
        self.config = default_config()


@unittest.skipUnless(HAVE_QT, "PySide6 未安装")
class HeartbeatTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.out = self.root / "out"
        self.out.mkdir()
        self.archive = self.root / "a.7z"
        self.archive.write_bytes(b"not-a-real-archive")

        self.store = TaskStore(self.root / "state.db")
        self._manager = None
        self._window = None

    def tearDown(self):
        if self._window is not None:
            self._window.close()
            self._window = None
        if self._manager is not None:
            self._manager.shutdown(wait=True)
            self._manager = None

    @staticmethod
    def _wait_until(predicate, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            QTest.qWait(50)
        return predicate()

    def _slow_manager(self, seconds=1.5):
        def execute(task, cancel):
            task.stage = Stage.EXTRACT
            task.progress = 0.5
            time.sleep(seconds)
            task.progress = 1.0
            task.status = TaskStatus.DONE

        manager = TaskManager(self.store, execute, skip_processed=False)
        bridge = EventBridge()
        manager.on_event = bridge.task_event.emit
        return manager, bridge

    def test_timer_keeps_ticking_while_task_runs(self):
        manager, bridge = self._slow_manager(1.5)
        self._manager = manager
        runtime = FakeRuntime(manager, self.out)
        window = MainWindow(runtime, bridge, show_batch_summary=False)
        self._window = window
        window.show()

        ticks = [0]
        timer = QTimer()
        timer.setInterval(50)
        timer.timeout.connect(lambda: ticks.__setitem__(0, ticks[0] + 1))
        timer.start()
        self.addCleanup(timer.stop)

        window.add_paths([str(self.archive)])
        window.start()

        QTest.qWait(700)
        self.assertGreaterEqual(ticks[0], 5, "UI 定时器在解压期间被阻塞")
        self.assertNotEqual(window.model.tasks[0].status, TaskStatus.DONE)

        self.assertTrue(
            self._wait_until(lambda: window.model.tasks[0].status == TaskStatus.DONE),
            "任务未在预期时间内完成",
        )
        task = window.model.tasks[0]
        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertEqual(window.model.data(window.model.index(0, 3)), "100%")
        self.assertTrue(
            self._wait_until(lambda: "完成 1" in window.count_label.text()),
            "完成计数未刷新",
        )

    def test_events_reach_model_and_log(self):
        manager, bridge = self._slow_manager(0.05)
        self._manager = manager
        window = MainWindow(FakeRuntime(manager, self.out), bridge, show_batch_summary=False)
        self._window = window
        window.show()

        window.add_paths([str(self.archive)])
        window.start()
        self.assertTrue(
            self._wait_until(lambda: "[done]" in window.log_view.toPlainText()),
            "done 事件未送达 UI",
        )

        self.assertEqual(window.model.rowCount(), 1)
        self.assertIn("[done]", window.log_view.toPlainText())
        self.assertIn("共 1", window.count_label.text())


if __name__ == "__main__":
    unittest.main()
