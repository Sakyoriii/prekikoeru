from __future__ import annotations

import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.diagnostics import collect_environment_report, export_diagnostics  # noqa: E402
from prekikoeru.core.appdirs import app_paths  # noqa: E402
from prekikoeru.core.config import default_config  # noqa: E402
from prekikoeru.core.tasks import Task, TaskStatus  # noqa: E402
from prekikoeru.infra.sqlite.state import TaskStore  # noqa: E402


class DiagnosticsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.paths = app_paths(Path(self._tmp.name) / "data").ensure()
        self.store = TaskStore(self.paths.state)
        self.config = default_config()
        self.runtime = SimpleNamespace(
            paths=self.paths,
            store=self.store,
            config=self.config,
            output_dir=Path(self._tmp.name) / "out",
            sevenzip=None,
            interrupted=[],
        )

    def test_environment_report_probes_paths(self):
        report = collect_environment_report(self.runtime)
        self.assertIn("完整性级别", report)
        self.assertIn("数据目录: 可写", report)
        self.assertIn("输出目录", report)
        self.assertIn("子进程", report)

    def test_export_contains_summary_tasks_config(self):
        task = Task(source=Path("a.7z"), name="a.7z", status=TaskStatus.FAILED, password="secret")
        task.error = None
        self.store.upsert_task(task)

        target = export_diagnostics(
            self.runtime,
            log_text="[done] a.7z",
            destination=Path(self._tmp.name) / "diag.zip",
        )
        with zipfile.ZipFile(target) as archive:
            names = set(archive.namelist())
            self.assertIn("summary.json", names)
            self.assertIn("tasks.json", names)
            self.assertIn("config.yaml", names)
            self.assertIn("ui-log.txt", names)
            tasks = json.loads(archive.read("tasks.json"))
            summary = json.loads(archive.read("summary.json"))

        self.assertEqual(summary["tasks_total"], 1)
        self.assertEqual(summary["task_counts"]["failed"], 1)
        self.assertEqual(tasks[0]["status"], "failed")
        self.assertNotIn("password", tasks[0])


if __name__ == "__main__":
    unittest.main()
