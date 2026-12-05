from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

    from prekikoeru.core.config import default_config, load_config, save_config
    from prekikoeru.core.models import ArchiveEntry, ArchiveInfo
    from prekikoeru.core.tasks import Stage, Task, TaskError, TaskStatus
    from prekikoeru.ui.main_window import EventBridge, MainWindow

    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False


class FakeManager:
    def __init__(self):
        self.calls = []
        self.idle = True
        self.paused = False

    def submit(self, source, parent_id=None, force=False):
        self.calls.append(("submit", str(source), force))
        return Task(source=Path(source))

    def start(self):
        self.calls.append(("start",))

    def pause(self):
        self.paused = True

    def resume(self):
        self.paused = False

    def is_paused(self):
        return self.paused

    def cancel(self, task_id):
        self.calls.append(("cancel", task_id))
        return True

    def skip(self, task_id):
        self.calls.append(("skip", task_id))
        return True

    def retry(self, task_id):
        self.calls.append(("retry", task_id))
        return True

    def requeue_password_failed(self, values=None):
        self.calls.append(("passwords", list(values or [])))
        return []

    def remove_queued(self, task_ids):
        self.calls.append(("remove_queued", list(task_ids)))
        return len(task_ids)

    def is_idle(self):
        return self.idle

    def shutdown(self, wait=True):
        self.calls.append(("shutdown", wait))


class FakeRuntime:
    def __init__(self, manager, output_dir):
        self.manager = manager
        self.output_dir = Path(output_dir)
        self.config = default_config()


class OutputRuntime(FakeRuntime):
    def __init__(self, manager, output_dir, config_path):
        super().__init__(manager, output_dir)
        self.paths = SimpleNamespace(config=Path(config_path))
        self.pipeline = SimpleNamespace(output_root=Path(output_dir), config=self.config)
        self.rename_stage = SimpleNamespace(config=self.config.renaming)


def make_work_task() -> Task:
    info = ArchiveInfo(
        path=Path("RJ123456.7z"),
        format="7z",
        entries=[ArchiveEntry(path="a.wav", size=1024), ArchiveEntry(path="b.wav", size=2048)],
    )
    task = Task(
        source=Path("D:/dl/RJ123456.7z"),
        status=TaskStatus.DONE,
        stage=Stage.RENAME,
        progress=1.0,
        output_root=Path("D:/out/RJ123456"),
        archive=info,
    )
    task.operations = [
        {"op": "unnest", "from": "old", "to": "new"},
        {"op": "rename", "to": "新名字 [RJ123456]"},
    ]
    return task


@unittest.skipUnless(HAVE_QT, "PySide6 未安装")
class ActionsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.out = Path(self._tmp.name) / "out"
        self.out.mkdir()
        self.manager = FakeManager()
        self.window = MainWindow(
            FakeRuntime(self.manager, self.out),
            EventBridge(),
            show_batch_summary=False,
        )
        self.window.show()
        self.addCleanup(self.window.close)

    def _add(self, *tasks):
        for task in tasks:
            self.window.model.add_task(task)
        self.window._refresh_counts()

    def _select(self, row):
        self.window.tree.clearSelection()
        self.window.tree.setCurrentIndex(self.window.model.index(row, 0))

    def test_overview_and_archive_tabs_follow_selection(self):
        task = make_work_task()
        self._add(task)
        self._select(0)

        overview = self.window.overview_view.toPlainText()
        self.assertIn(str(task.source), overview)
        self.assertIn("完成", overview)
        self.assertIn("unnest", overview)
        self.assertEqual(self.window.archive_model.rowCount(), 2)
        self.assertEqual(self.window.archive_model.data(self.window.archive_model.index(0, 1)), "1.0 KB")

    def test_overall_progress_averages_tasks(self):
        done = make_work_task()
        running = Task(source=Path("D:/dl/b.7z"), status=TaskStatus.EXTRACTING, progress=0.5)
        self._add(done, running)
        self.assertEqual(self.window.overall.value(), 75)

    def test_selection_actions_call_manager(self):
        done = make_work_task()
        pending = Task(
            source=Path("D:/dl/b.7z"),
            status=TaskStatus.NEEDS_PASSWORD,
            stage=Stage.EXTRACT,
            error=TaskError("PK-1102", "没有匹配密码", Stage.EXTRACT),
        )
        self._add(done, pending)

        self._select(0)
        self.window.retry_selected()
        self.window.cancel_selected()
        self.assertIn(("retry", done.id), self.manager.calls)
        self.assertIn(("cancel", done.id), self.manager.calls)

        self._select(1)
        self.window.copy_error()
        self.assertIn("PK-1102", QApplication.clipboard().text())
        self.window.skip_selected()
        self.assertEqual(self.manager.calls[-1], ("skip", pending.id))

    def test_summary_text_counts_statuses(self):
        done = make_work_task()
        pending = Task(
            source=Path("D:/dl/b.7z"),
            status=TaskStatus.NEEDS_PASSWORD,
            error=TaskError("PK-1102", "没有匹配密码"),
        )
        failed = Task(
            source=Path("D:/dl/c.7z"),
            status=TaskStatus.FAILED,
            error=TaskError("PK-1101", "包损坏"),
        )
        self._add(done, pending, failed)
        self.window._batch_started_at = time.monotonic() - 65

        text = self.window._summary_text()
        self.assertIn("完成 1", text)
        self.assertIn("待密码 1", text)
        self.assertIn("失败/关注 1", text)
        self.assertIn("包损坏", text)

    def test_operation_column_summary_and_markers(self):
        task = make_work_task()
        task.operations = [
            {"op": "unnest", "from": "a", "to": "b"},
            {"op": "filter", "rule": r"\.tmp$", "path": "x.tmp"},
            {"op": "rename_root", "from": "b", "to": "新名字 [RJ123456]"},
        ]
        self._add(task)
        model = self.window.model
        summary = model.data(model.index(0, 4))
        self.assertIn("去套娃", summary)
        self.assertIn("过滤 1", summary)
        self.assertIn("重命名", summary)

        font = model.data(model.index(0, 1), Qt.ItemDataRole.FontRole)
        self.assertTrue(font.bold())
        self.assertIsNotNone(model.data(model.index(0, 4), Qt.ItemDataRole.ForegroundRole))

    def test_open_output_creates_missing_directory(self):
        new_output = Path(self._tmp.name) / "not-yet-created"
        runtime = FakeRuntime(FakeManager(), new_output)
        window = MainWindow(runtime, EventBridge(), show_batch_summary=False)
        self.addCleanup(window.close)

        with mock.patch(
            "prekikoeru.ui.main_window.QDesktopServices.openUrl", return_value=True
        ) as open_url:
            window.open_output()

        self.assertTrue(new_output.is_dir())
        self.assertTrue(open_url.called)

    def test_open_output_falls_back_to_builtin_tree(self):
        new_output = Path(self._tmp.name) / "fallback-dir"
        new_output.mkdir()
        window = MainWindow(
            FakeRuntime(FakeManager(), new_output),
            EventBridge(),
            show_batch_summary=False,
        )
        self.addCleanup(window.close)

        with mock.patch(
            "prekikoeru.ui.main_window.QDesktopServices.openUrl", return_value=False
        ), mock.patch("prekikoeru.ui.main_window.QMessageBox.warning") as warning:
            window.open_output()

        self.assertIs(window.tabs.currentWidget(), window.result_tree)
        warning.assert_not_called()

    def test_clear_tasks_empties_model(self):
        self._add(make_work_task())
        with mock.patch(
            "prekikoeru.ui.main_window.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            self.window.clear_tasks()
        self.assertEqual(self.window.model.rowCount(), 0)

    def test_extraction_mode_single_or_parallel(self):
        task = make_work_task()
        task.archive = ArchiveInfo(
            entries=[
                ArchiveEntry(path=f"{i}.wav", size=1024, encrypted=True) for i in range(5)
            ]
        )
        self.assertEqual(self.window._extraction_mode(task), "多线程 ×4")
        task.archive.solid = True
        self.assertEqual(self.window._extraction_mode(task), "单线程")
        self.window.runtime.config.extraction.strategy = "single"
        self.assertEqual(self.window._extraction_mode(task), "单线程")

    def test_child_task_is_nested_under_parent(self):
        parent = make_work_task()
        parent.name = "父任务"
        child = Task(
            source=Path("D:/dl/RJ123456.7z"),
            parent_id=parent.id,
            name="子任务",
            status=TaskStatus.DONE,
        )
        self._add(parent, child)
        root = self.window.model.index(0, 0)
        self.assertEqual(self.window.model.rowCount(), 1)
        self.assertEqual(self.window.model.rowCount(root), 1)
        child_index = self.window.model.index(0, 0, root)
        self.assertEqual(self.window.model.data(child_index), "完成")
        self.assertEqual(self.window.model.data(child_index, Qt.ItemDataRole.DisplayRole), "完成")

    def test_delete_selected_removes_queued_before_start(self):
        done = make_work_task()
        pending = Task(source=Path("D:/dl/b.7z"), status=TaskStatus.QUEUED)
        self._add(done, pending)
        self._select(1)
        with mock.patch(
            "prekikoeru.ui.main_window.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            self.window.delete_selected()
        self.assertIn(("remove_queued", [pending.id]), self.manager.calls)
        self.assertEqual(self.window.model.rowCount(), 1)

    def test_clear_button_is_below_tree_not_toolbar(self):
        self.assertIsInstance(self.window.clear_button, QPushButton)
        action_texts = {action.text() for action in self.window.findChildren(QAction)}
        self.assertNotIn("清空列表", action_texts)

    def test_batch_done_pauses_queue(self):
        self.window._batch_started = True
        self.window._check_batch_done()
        self.assertTrue(self.manager.is_paused())
        self.assertEqual(self.window.run_state_label.text(), "已完成")

    def test_run_controls_are_separate_from_toolbar(self):
        self.assertIsInstance(self.window.start_button, QPushButton)
        self.assertIsInstance(self.window.pause_button, QPushButton)
        action_texts = {action.text() for action in self.window.findChildren(QAction)}
        self.assertNotIn("开始", action_texts)
        self.assertNotIn("暂停", action_texts)

    def test_output_path_applies_and_persists(self):
        config_path = Path(self._tmp.name) / "config.yaml"
        save_config(default_config(), config_path)
        manager = FakeManager()
        runtime = OutputRuntime(manager, self.out, config_path)
        window = MainWindow(runtime, EventBridge(), show_batch_summary=False)
        self.addCleanup(window.close)

        new_output = Path(self._tmp.name) / "new-output"
        window._apply_output_path(str(new_output))

        self.assertEqual(runtime.config.paths.output, str(new_output))
        self.assertEqual(runtime.pipeline.output_root, new_output)
        self.assertEqual(window.output_edit.text(), str(new_output))
        self.assertTrue(new_output.is_dir())
        self.assertEqual(load_config(config_path).config.paths.output, str(new_output))


if __name__ == "__main__":
    unittest.main()
