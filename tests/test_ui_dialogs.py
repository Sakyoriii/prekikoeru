from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QApplication, QFrame

    from prekikoeru.core.config import FilterRule, default_config, load_config, save_config
    from prekikoeru.core.passwords import PasswordLibrary, TemporaryPasswordStore
    from prekikoeru.core.tasks import Task
    from prekikoeru.infra.sqlite.state import TaskStore
    from prekikoeru.ui.password_dialog import PasswordDialog
    from prekikoeru.ui.settings_dialog import SettingsDialog
    from prekikoeru.ui.app import _icon_path

    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False


@unittest.skipUnless(HAVE_QT, "PySide6 未安装")
class SettingsDialogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls._tmp = tempfile.TemporaryDirectory()
        cls.config_path = Path(cls._tmp.name) / "config.yaml"
        save_config(default_config(), cls.config_path)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def setUp(self):
        self.dialog = SettingsDialog(default_config(), self.config_path)
        self.addCleanup(self.dialog.close)

    def test_collect_config_roundtrip(self):
        self.dialog.template_edit.setText("{rjcode} - {work_name}")
        self.dialog.parallel_spin.setValue(3)
        self.dialog.output_edit.setText("D:/out")
        self.dialog.pre_rules.set_rules([FilterRule(pattern=r"\.tmp$", description="临时")])

        config = self.dialog.collect_config()
        self.assertEqual(config.renaming.template, "{rjcode} - {work_name}")
        self.assertEqual(config.extraction.max_parallel, 3)
        self.assertEqual(config.paths.output, "D:/out")
        self.assertEqual(config.filters.pre[0].pattern, r"\.tmp$")
        self.assertEqual(config.filters.pre[0].description, "临时")
        self.assertEqual(self.dialog.validate(), [])

    def test_icon_path_resolves_in_source_tree(self):
        icon = _icon_path()
        self.assertIsNotNone(icon)
        self.assertEqual(icon.name, "icon.ico")

    def test_tooltips_and_rename_header(self):
        for name in ("output_edit", "parallel_spin", "template_edit", "proxy_edit"):
            self.assertTrue(getattr(self.dialog, name).toolTip(), name)
        self.assertIn("模板", self.dialog.tabs.tabToolTip(3))
        headers = [
            widget
            for widget in self.dialog.findChildren(QFrame)
            if widget.objectName() == "settingsHeader"
        ]
        self.assertEqual(len(headers), 6)
        self.assertIn("8250df", self.dialog.tabs.widget(3).layout().itemAt(0).widget().styleSheet())

    def test_relative_paths_are_shown_absolute(self):
        self.assertTrue(Path(self.dialog.output_edit.text()).is_absolute())
        self.assertTrue(Path(self.dialog.recycle_edit.text()).is_absolute())

    def test_invalid_template_blocks_validation(self):
        self.dialog.template_edit.setText("{nope}")
        errors = self.dialog.validate()
        self.assertTrue(any("未知变量" in error for error in errors))
        self.assertIn("模板变量不存在", self.dialog.preview_label.text())

    def test_preview_updates(self):
        self.dialog.template_edit.setText("{rjcode} {work_name}")
        self.assertIn("RJ123456", self.dialog.preview_label.text())

    def test_filter_tester(self):
        self.dialog.filter_pattern_edit.setText(r"\.wav$")
        self.dialog.filter_sample_edit.setText("sub/track.wav")
        self.assertIn("命中", self.dialog.filter_result_label.text())

        self.dialog.filter_pattern_edit.setText("(")
        self.assertIn("正则无效", self.dialog.filter_result_label.text())

    def test_save_writes_config(self):
        self.dialog.template_edit.setText("{rjcode} {maker_name}")
        self.dialog.save()
        self.assertIsNotNone(self.dialog.saved_config)
        loaded = load_config(self.config_path)
        self.assertEqual(loaded.config.renaming.template, "{rjcode} {maker_name}")


class FakeManager:
    def __init__(self):
        self.calls = []

    def requeue_password_failed(self, values=None):
        self.calls.append(("requeue", list(values or [])))
        return [Task(source=Path("a.7z"))]

    def start(self):
        self.calls.append(("start",))


@unittest.skipUnless(HAVE_QT, "PySide6 未安装")
class PasswordDialogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.store = TaskStore(self.root / "state.db")
        self.library = PasswordLibrary()
        self.temp = TemporaryPasswordStore()
        self.dialog = PasswordDialog(
            self.library,
            self.temp,
            self.store,
            self.root / "passwords.json",
            manager=FakeManager(),
        )
        self.addCleanup(self.dialog.close)

    def test_add_library_and_temp_then_save(self):
        self.assertTrue(self.dialog._add_secret("library-secret"))
        self.assertFalse(self.dialog._add_secret("library-secret"))
        self.assertTrue(self.dialog.add_temp_password("temp-secret"))

        self.assertTrue(self.dialog.save())
        self.assertTrue((self.root / "passwords.json").exists())
        self.assertEqual(self.store.load_temp_passwords(), ["temp-secret"])
        self.assertEqual(self.library.find("library-secret").secret, "library-secret")

    def test_retry_all_requeues_and_starts(self):
        self.dialog.add_temp_password("good")
        self.dialog.retry_all()
        manager = self.dialog.manager
        self.assertIn(("requeue", ["good"]), manager.calls)
        self.assertIn(("start",), manager.calls)

    def test_clear_temp(self):
        self.dialog.add_temp_password("a")
        self.dialog.clear_temp()
        self.assertEqual(self.dialog.temp_passwords.items, [])
        self.assertEqual(self.dialog.temp_table.rowCount(), 0)


if __name__ == "__main__":
    unittest.main()
