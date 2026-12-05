from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from prekikoeru.core.passwords import PasswordEntry, PasswordLibrary, TemporaryPasswordStore
from prekikoeru.infra.sqlite.state import TaskStore

_HEADERS = ("密码", "启用", "命中", "最后命中", "创建时间")


class PasswordDialog(QDialog):
    """明文密码库 + 全局临时密码；不做遮罩（产品红线）。"""

    def __init__(
        self,
        library: PasswordLibrary,
        temp_passwords: TemporaryPasswordStore,
        store: TaskStore,
        passwords_path: Path,
        manager=None,
        parent=None,
    ):
        super().__init__(parent)
        self.setWindowTitle("密码库")
        self.resize(760, 520)
        self.library = library
        self.temp_passwords = temp_passwords
        self.store = store
        self.passwords_path = Path(passwords_path)
        self.manager = manager
        self._build_ui()
        self.refresh()

    # ---- UI ------------------------------------------------------------
    def _build_ui(self) -> None:
        self.tabs = QTabWidget(self)
        self.tabs.addTab(self._build_library_tab(), "密码库")
        self.tabs.addTab(self._build_temp_tab(), "临时密码")

        note = QLabel("密码以明文保存，界面上不做遮罩。", self)
        note.setStyleSheet("color:#bc4c00")

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Close,
            self,
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("关闭")
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)

        retry_button = QPushButton("补充密码并重试全部", self)
        retry_button.clicked.connect(self.retry_all)
        retry_button.setEnabled(self.manager is not None)

        bottom = QHBoxLayout()
        bottom.addWidget(note)
        bottom.addStretch(1)
        bottom.addWidget(retry_button)
        bottom.addWidget(buttons)

        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs)
        layout.addLayout(bottom)

    def _build_library_tab(self) -> QWidget:
        page = QWidget(self)
        self.library_table = QTableWidget(0, len(_HEADERS), page)
        self.library_table.setHorizontalHeaderLabels(list(_HEADERS))
        self.library_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.library_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.library_table.horizontalHeader().setStretchLastSection(True)
        self.library_table.setColumnWidth(0, 240)
        self.library_table.setColumnWidth(1, 50)
        self.library_table.setColumnWidth(2, 60)
        self.library_table.setColumnWidth(3, 150)

        add_button = QPushButton("添加", page)
        add_button.clicked.connect(self.add_entry)
        edit_button = QPushButton("编辑", page)
        edit_button.clicked.connect(self.edit_entry)
        remove_button = QPushButton("删除", page)
        remove_button.clicked.connect(self.remove_entries)
        toggle_button = QPushButton("启用/停用", page)
        toggle_button.clicked.connect(self.toggle_enabled)
        import_button = QPushButton("导入…", page)
        import_button.clicked.connect(self.import_passwords)
        export_button = QPushButton("导出…", page)
        export_button.clicked.connect(self.export_passwords)

        buttons = QHBoxLayout()
        for button in (
            add_button,
            edit_button,
            remove_button,
            toggle_button,
            import_button,
            export_button,
        ):
            buttons.addWidget(button)
        buttons.addStretch(1)

        layout = QVBoxLayout(page)
        layout.addWidget(self.library_table, 1)
        layout.addLayout(buttons)
        return page

    def _build_temp_tab(self) -> QWidget:
        page = QWidget(self)
        self.temp_table = QTableWidget(0, 1, page)
        self.temp_table.setHorizontalHeaderLabels(["临时密码（按尝试顺序）"])
        self.temp_table.horizontalHeader().setStretchLastSection(True)
        self.temp_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.temp_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)

        add_button = QPushButton("添加", page)
        add_button.clicked.connect(self.add_temp_dialog)
        remove_button = QPushButton("删除选中", page)
        remove_button.clicked.connect(self.remove_temp_selected)
        clear_button = QPushButton("清空", page)
        clear_button.clicked.connect(self.clear_temp)

        buttons = QHBoxLayout()
        buttons.addWidget(add_button)
        buttons.addWidget(remove_button)
        buttons.addWidget(clear_button)
        buttons.addStretch(1)

        layout = QVBoxLayout(page)
        layout.addWidget(
            QLabel("临时密码对所有待解压任务生效，新的在前；保存在 state.db 的 temp_passwords 表。", page)
        )
        layout.addWidget(self.temp_table, 1)
        layout.addLayout(buttons)
        return page

    # ---- 刷新 ----------------------------------------------------------
    def refresh(self) -> None:
        entries = list(self.library.entries)
        self.library_table.setRowCount(0)
        for entry in entries:
            row = self.library_table.rowCount()
            self.library_table.insertRow(row)
            secret_item = QTableWidgetItem(entry.secret)
            secret_item.setData(Qt.ItemDataRole.UserRole, entry.id)
            self.library_table.setItem(row, 0, secret_item)
            enabled_item = QTableWidgetItem("是" if entry.enabled else "否")
            self.library_table.setItem(row, 1, enabled_item)
            self.library_table.setItem(row, 2, QTableWidgetItem(str(entry.hits)))
            last_hit = entry.last_hit_at.strftime("%Y-%m-%d %H:%M:%S") if entry.last_hit_at else ""
            self.library_table.setItem(row, 3, QTableWidgetItem(last_hit))
            self.library_table.setItem(
                row, 4, QTableWidgetItem(entry.created_at.strftime("%Y-%m-%d %H:%M:%S"))
            )

        self.temp_table.setRowCount(0)
        for value in self.temp_passwords.items:
            row = self.temp_table.rowCount()
            self.temp_table.insertRow(row)
            item = QTableWidgetItem(value)
            item.setData(Qt.ItemDataRole.UserRole, value)
            self.temp_table.setItem(row, 0, item)

    # ---- 密码库操作 ----------------------------------------------------
    def selected_entries(self) -> List[PasswordEntry]:
        entries = []
        for row in sorted({index.row() for index in self.library_table.selectedIndexes()}):
            item = self.library_table.item(row, 0)
            if item is None:
                continue
            entry = self.library.find_by_id(item.data(Qt.ItemDataRole.UserRole))
            if entry is not None:
                entries.append(entry)
        return entries

    def _add_secret(self, secret: str) -> bool:
        secret = (secret or "").strip()
        if not secret:
            return False
        if self.library.find(secret) is not None:
            return False
        self.library.add(secret)
        self.refresh()
        return True

    def add_entry(self) -> None:
        secret, ok = QInputDialog.getText(self, "添加密码", "密码（明文）：")
        if ok:
            if not self._add_secret(secret):
                self._warn_exists()

    def edit_entry(self) -> None:
        entries = self.selected_entries()
        if len(entries) != 1:
            QMessageBox.information(self, "编辑", "请选中一条记录。")
            return
        entry = entries[0]
        secret, ok = QInputDialog.getText(self, "编辑密码", "密码（明文）：", text=entry.secret)
        if not ok:
            return
        secret = (secret or "").strip()
        if not secret:
            return
        duplicate = self.library.find(secret)
        if duplicate is not None and duplicate.id != entry.id:
            self._warn_exists()
            return
        entry.secret = secret
        self.refresh()

    def remove_entries(self) -> None:
        entries = self.selected_entries()
        if not entries:
            return
        for entry in entries:
            self.library.remove(entry.id)
        self.refresh()

    def toggle_enabled(self) -> None:
        for entry in self.selected_entries():
            entry.enabled = not entry.enabled
        self.refresh()

    def _warn_exists(self) -> None:
        QMessageBox.information(self, "重复", "该密码已存在。")

    def import_passwords(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "导入密码", "", "密码文件 (*.json *.txt);;所有文件 (*)"
        )
        if not path:
            return
        source = Path(path)
        try:
            if source.suffix.lower() == ".json":
                imported = PasswordLibrary.load(source)
            else:
                imported = PasswordLibrary.from_legacy_text(
                    source.read_text(encoding="utf-8", errors="replace")
                )
        except (OSError, ValueError) as err:
            QMessageBox.critical(self, "导入失败", str(err))
            return
        added = 0
        for entry in imported.entries:
            if self._add_secret(entry.secret):
                added += 1
        self.refresh()
        QMessageBox.information(self, "导入完成", f"新增 {added} 条密码。")

    def export_passwords(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "导出密码", "passwords.json", "JSON (*.json)")
        if not path:
            return
        try:
            self.library.save(Path(path))
        except OSError as err:
            QMessageBox.critical(self, "导出失败", str(err))

    # ---- 临时密码操作 --------------------------------------------------
    def add_temp_dialog(self) -> None:
        text, ok = QInputDialog.getMultiLineText(self, "添加临时密码", "每行一个密码：")
        if not ok:
            return
        added = 0
        for line in text.splitlines():
            if self._add_temp(line):
                added += 1
        self.refresh()
        if not added:
            self._warn_exists()

    def _add_temp(self, value: str) -> bool:
        value = (value or "").strip()
        if not value:
            return False
        return bool(self.temp_passwords.add(value))

    def add_temp_password(self, value: str) -> bool:
        added = self._add_temp(value)
        if added:
            self.refresh()
        return added

    def remove_temp_selected(self) -> None:
        values = []
        for row in sorted({index.row() for index in self.temp_table.selectedIndexes()}):
            item = self.temp_table.item(row, 0)
            if item is not None:
                values.append(item.data(Qt.ItemDataRole.UserRole))
        for value in values:
            self.temp_passwords.remove(value)
        self.refresh()

    def clear_temp(self) -> None:
        self.temp_passwords.clear()
        self.refresh()

    # ---- 保存/重试 -----------------------------------------------------
    def save(self) -> bool:
        try:
            self.library.save(self.passwords_path)
            self.store.save_temp_passwords(self.temp_passwords.items)
        except OSError as err:
            QMessageBox.critical(self, "保存失败", str(err))
            return False
        return True

    def retry_all(self) -> None:
        if self.manager is None:
            return
        if not self.save():
            return
        values = self.temp_passwords.items
        if not values:
            QMessageBox.information(self, "重试", "请先添加临时密码。")
            return
        requeued = self.manager.requeue_password_failed(values)
        if requeued:
            self.manager.start()
        self.accept()

    def accept(self) -> None:
        self.save()
        super().accept()
