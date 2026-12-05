from __future__ import annotations

import html
import time
from pathlib import Path
from typing import List, Optional

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFileDialog,
    QFileSystemModel,
    QFrame,
    QHeaderView,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTabWidget,
    QTextBrowser,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from prekikoeru.app.diagnostics import collect_environment_report
from prekikoeru.app.diagnostics import export_diagnostics as build_diagnostics
from prekikoeru.app.task_manager import TaskEvent
from prekikoeru.core.scan import expand_inputs
from prekikoeru.core.config import save_config
from prekikoeru.core.paths import writable_error
from prekikoeru.core.tasks import Stage, Task, TaskStatus
from prekikoeru.infra.dlsite.client import DlsiteClient, HttpxTransport
from prekikoeru.ui.delegate import ProgressDelegate
from prekikoeru.ui.models import (
    ArchiveEntryModel,
    STATUS_LABELS,
    STAGE_LABELS,
    TaskTableModel,
    format_size,
)
from prekikoeru.ui.password_dialog import PasswordDialog
from prekikoeru.ui.settings_dialog import SettingsDialog

_TERMINAL = {
    TaskStatus.DONE,
    TaskStatus.FAILED,
    TaskStatus.CANCELLED,
    TaskStatus.SKIPPED,
    TaskStatus.NEEDS_PASSWORD,
    TaskStatus.NEEDS_ATTENTION,
}
_RUNNING = {
    TaskStatus.PROBING,
    TaskStatus.EXTRACTING,
    TaskStatus.UNNESTING,
    TaskStatus.SCANNING,
    TaskStatus.INSERT_RJ,
    TaskStatus.FILTERING,
    TaskStatus.RENAMING,
}


class EventBridge(QObject):
    """把 worker 线程的 TaskEvent 通过 queued signal 送到 UI 线程。"""

    task_event = Signal(object)


class MainWindow(QMainWindow):
    def __init__(self, runtime, bridge: EventBridge, parent=None, *, show_batch_summary: bool = True):
        super().__init__(parent)
        self.runtime = runtime
        self.bridge = bridge
        self.show_batch_summary = show_batch_summary
        self.model = TaskTableModel(self)
        self.archive_model = ArchiveEntryModel(self)
        self._batch_started = False
        self._batch_finished = False
        self._batch_started_at: Optional[float] = None
        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.timeout.connect(lambda: self.status_message.setText("就绪"))
        self._build_ui()
        self.bridge.task_event.connect(self._on_task_event)
        self._refresh_counts()

        self._summary_timer = QTimer(self)
        self._summary_timer.setInterval(500)
        self._summary_timer.timeout.connect(self._check_batch_done)
        self._summary_timer.start()
        if getattr(runtime, "interrupted", None):
            QTimer.singleShot(0, self._prompt_interrupted)
        QTimer.singleShot(0, self._check_output_writable)

    def _flash(self, message: str, timeout: int = 5000) -> None:
        """状态栏消息走独立标签，避免和进度条/计数争 QStatusBar 的消息区。"""
        self.status_message.setText(message)
        self._status_timer.stop()
        if timeout:
            self._status_timer.start(timeout)

    # ---- UI 组装 -------------------------------------------------------
    def _build_ui(self) -> None:
        self.setWindowTitle("prekikoeru")
        self.resize(1180, 760)
        self.setAcceptDrops(True)

        toolbar = self.addToolBar("文件")
        toolbar.setMovable(False)
        tools_menu = self.menuBar().addMenu("工具")
        self.environment_action = QAction("环境诊断…", self)
        self.environment_action.triggered.connect(self.show_environment_report)
        tools_menu.addAction(self.environment_action)
        self.diagnostics_action = QAction("导出诊断包…", self)
        self.diagnostics_action.triggered.connect(self.export_diagnostics)
        tools_menu.addAction(self.diagnostics_action)
        self.add_files_action = QAction("添加文件", self)
        self.add_files_action.triggered.connect(self.choose_files)
        self.add_folder_action = QAction("添加文件夹", self)
        self.add_folder_action.triggered.connect(self.choose_folder)
        self.password_action = QAction("补充密码", self)
        self.password_action.triggered.connect(self.add_passwords)
        self.password_library_action = QAction("密码库", self)
        self.password_library_action.triggered.connect(self.open_passwords)
        self.settings_action = QAction("设置", self)
        self.settings_action.triggered.connect(self.open_settings)
        for action in (
            self.add_files_action,
            self.add_folder_action,
            self.password_action,
            self.password_library_action,
            self.settings_action,
        ):
            toolbar.addAction(action)

        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        left_panel = QWidget(splitter)
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(4)
        self.tree = QTreeView(left_panel)
        self.tree.setModel(self.model)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setRootIsDecorated(True)
        self.tree.setItemsExpandable(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setItemDelegateForColumn(
            TaskTableModel.COL_PROGRESS, ProgressDelegate(self.tree)
        )
        self.tree.setAlternatingRowColors(True)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._show_context_menu)
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(TaskTableModel.COL_NAME, QHeaderView.ResizeMode.Stretch)
        self.tree.setColumnWidth(TaskTableModel.COL_STATUS, 80)
        self.tree.setColumnWidth(TaskTableModel.COL_STAGE, 80)
        self.tree.setColumnWidth(TaskTableModel.COL_PROGRESS, 110)
        self.tree.setColumnWidth(TaskTableModel.COL_OPERATIONS, 160)
        self.tree.selectionModel().selectionChanged.connect(self._show_selected)
        left_layout.addWidget(self.tree, 1)
        bottom_bar = QHBoxLayout()
        bottom_bar.setContentsMargins(0, 0, 0, 0)
        self.clear_button = QPushButton("清空列表", left_panel)
        self.clear_button.setToolTip("清空任务列表（不删除 state.db 历史）")
        self.clear_button.clicked.connect(self.clear_tasks)
        bottom_bar.addStretch(1)
        bottom_bar.addWidget(self.clear_button)
        left_layout.addLayout(bottom_bar)

        self.tabs = QTabWidget(splitter)
        self.overview_view = QTextBrowser(self.tabs)
        self.overview_view.setOpenExternalLinks(False)
        self.tabs.addTab(self.overview_view, "概览")

        self.archive_tree = QTreeView(self.tabs)
        self.archive_tree.setModel(self.archive_model)
        self.archive_tree.setAlternatingRowColors(True)
        self.archive_tree.header().setStretchLastSection(False)
        self.archive_tree.setColumnWidth(1, 110)
        self.archive_tree.setColumnWidth(2, 60)
        self.archive_tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tabs.addTab(self.archive_tree, "包内结构")

        self.result_model = QFileSystemModel(self)
        self.result_model.setRootPath("")
        self.result_tree = QTreeView(self.tabs)
        self.result_tree.setModel(self.result_model)
        self.result_tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        for column in range(1, 4):
            self.result_tree.setColumnHidden(column, True)
        self.tabs.addTab(self.result_tree, "结果")

        self.log_view = QPlainTextEdit(self.tabs)
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(3000)
        self.tabs.addTab(self.log_view, "日志")

        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([720, 480])

        container = QWidget(self)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addWidget(self._build_run_bar())
        layout.addWidget(self._build_output_bar())
        layout.addWidget(splitter, 1)
        self.setCentralWidget(container)

        self.overall = QProgressBar(self)
        self.overall.setRange(0, 100)
        self.overall.setValue(0)
        self.overall.setFixedWidth(240)
        self.overall.setFormat("总进度 %p%")
        self.current_label = QLabel("拖入压缩包/文件夹", self)
        self.current_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.status_message = QLabel("就绪", self)
        self.count_label = QLabel("", self)
        self.statusBar().addWidget(self.overall)
        self.statusBar().addWidget(self.current_label, 1)
        self.statusBar().addWidget(self.status_message, 1)
        self.statusBar().addPermanentWidget(self.count_label)
        self._set_result_root(Path(self.runtime.output_dir))

    def _build_run_bar(self) -> QWidget:
        bar = QFrame(self)
        bar.setObjectName("runBar")
        bar.setFixedHeight(58)
        bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        bar.setStyleSheet(
            "QFrame#runBar { background:#f6f8fa; border:1px solid #d0d7de; border-radius:6px; }"
            "QPushButton#startButton { background:#2da44e; color:white; font-weight:600;"
            " padding:7px 32px; border-radius:4px; }"
            "QPushButton#pauseButton { font-weight:600; padding:7px 22px; }"
        )
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(10, 6, 10, 6)
        self.start_button = QPushButton("开始", bar)
        self.start_button.setObjectName("startButton")
        self.start_button.setMinimumHeight(36)
        self.start_button.setToolTip("开始处理队列中的任务")
        self.pause_button = QPushButton("暂停", bar)
        self.pause_button.setObjectName("pauseButton")
        self.pause_button.setMinimumHeight(36)
        self.pause_button.setToolTip("当前任务完成后再暂停队列")
        self.run_state_label = QLabel("就绪", bar)
        self.extract_mode_label = QLabel("", bar)
        self.extract_mode_label.setStyleSheet("color:#57606a")
        self.extract_mode_label.setToolTip("当前解压线程模式：由 extraction.max_parallel/strategy 决定")
        self.start_button.clicked.connect(self.start)
        self.pause_button.clicked.connect(self.toggle_pause)
        layout.addWidget(self.start_button)
        layout.addWidget(self.pause_button)
        layout.addSpacing(18)
        layout.addWidget(self.run_state_label)
        layout.addWidget(self.extract_mode_label)
        layout.addStretch(1)
        return bar

    def _build_output_bar(self) -> QWidget:
        bar = QWidget(self)
        bar.setFixedHeight(38)
        bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(2, 0, 2, 2)
        label = QLabel("输出目录", bar)
        label.setStyleSheet("font-weight:600")
        self.output_edit = QLineEdit(str(self.runtime.output_dir), bar)
        self.output_edit.setClearButtonEnabled(True)
        self.output_edit.setPlaceholderText("解压结果保存到这里")
        self.output_edit.editingFinished.connect(self._on_output_edited)
        browse_button = QPushButton("浏览…", bar)
        browse_button.clicked.connect(self.choose_output_dir)
        open_button = QPushButton("打开", bar)
        open_button.clicked.connect(self.open_output)
        layout.addWidget(label)
        layout.addWidget(self.output_edit, 1)
        layout.addWidget(browse_button)
        layout.addWidget(open_button)
        return bar

    # ---- 输出目录 ------------------------------------------------------
    def _check_output_writable(self) -> None:
        path = Path(self.runtime.output_dir)
        error = writable_error(path)
        if error is not None:
            QMessageBox.warning(
                self,
                "输出目录不可写",
                f"{path}\n{error}\n\n解压会失败；请在上方输出目录或设置里改到可写位置。",
            )

    def choose_output_dir(self) -> None:
        start = self.output_edit.text().strip() or str(Path.cwd())
        path = QFileDialog.getExistingDirectory(self, "选择输出目录", start)
        if path:
            self._apply_output_path(path)

    def _on_output_edited(self) -> None:
        self._apply_output_path(self.output_edit.text())

    def _apply_output_path(self, raw: str) -> None:
        raw = (raw or "").strip()
        if not raw:
            self.output_edit.setText(str(self.runtime.output_dir))
            return
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = Path.cwd() / path
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as err:
            QMessageBox.warning(self, "输出目录不可用", str(err))
            self.output_edit.setText(str(self.runtime.output_dir))
            return
        error = writable_error(path)
        if error is not None:
            QMessageBox.warning(
                self,
                "输出目录不可写",
                f"{path}\n{error}\n\n这个目录无法写入，解压会失败；请换一个可写目录。",
            )
            self.output_edit.setText(str(self.runtime.output_dir))
            return
        self.runtime.config.paths.output = str(path)
        pipeline = getattr(self.runtime, "pipeline", None)
        if pipeline is not None:
            pipeline.output_root = path
        self.output_edit.setText(str(path))
        config_path = getattr(getattr(self.runtime, "paths", None), "config", None)
        if config_path is not None:
            try:
                save_config(self.runtime.config, Path(config_path))
            except OSError as err:
                self._flash(f"输出目录已生效，但保存配置失败：{err}", 8000)
        self._set_result_root(path)
        self._flash(f"输出目录：{path}", 5000)

    # ---- 输入 ----------------------------------------------------------
    def choose_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "选择压缩包", str(self.runtime.output_dir), "压缩包 (*.7z *.zip *.rar *.001)"
        )
        if files:
            self.add_paths(files)

    def choose_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择包含压缩包的目录")
        if folder:
            self.add_paths([folder])

    def add_paths(self, paths: List[str]) -> None:
        try:
            # 合并与去重都在 TaskManager.submit 里做，界面只负责展开目录
            sources = expand_inputs(paths)
        except OSError as err:
            QMessageBox.warning(self, "无法添加", str(err))
            return
        if not sources:
            self._flash("没有找到可处理的压缩包", 5000)
            return
        manager = self.runtime.manager
        submitted = 0
        for task in manager.submit_many(sources):
            self.model.add_task(task)
            submitted += 1
        self._flash(f"已添加 {submitted} 个任务", 5000)
        if manager.is_paused():
            self.run_state_label.setText("待开始")
        self._refresh_counts()

    def clear_tasks(self) -> None:
        if not self.model.tasks:
            return
        manager = self.runtime.manager
        if manager is not None and not manager.is_idle():
            QMessageBox.warning(self, "无法清空", "还有任务在排队或运行，请先取消/等待完成。")
            return
        answer = QMessageBox.question(
            self,
            "清空列表",
            "清空左侧任务列表？\nstate.db 中的历史任务和 processed 记录不会删除。",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.model.reset_tasks()
        self.archive_model.set_entries([])
        self.tree.clearSelection()
        self.current_label.setText("拖入压缩包/文件夹")
        self._refresh_counts()
        self._flash("任务列表已清空", 5000)

    # ---- 任务操作 ------------------------------------------------------
    def start(self) -> None:
        if not self.model.tasks:
            self._flash("没有任务", 3000)
            return
        if self.runtime.manager is None:
            self._flash("当前没有可用的 7z 运行时", 5000)
            return
        self._begin_batch()
        self.runtime.manager.resume()
        self.pause_button.setText("暂停")
        self.run_state_label.setText("运行中")
        self.runtime.manager.start()
        self._flash("运行中")

    def toggle_pause(self) -> None:
        manager = self.runtime.manager
        if manager is None:
            return
        if manager.is_paused():
            manager.resume()
            self.pause_button.setText("暂停")
            self.run_state_label.setText("运行中")
            self._flash("已继续", 5000)
        else:
            manager.pause()
            self.pause_button.setText("继续")
            self.run_state_label.setText("已暂停")
            self._flash("已暂停（当前任务完成后生效）", 8000)

    def _begin_batch(self) -> None:
        self._batch_started = True
        self._batch_finished = False
        self._batch_started_at = time.monotonic()

    def cancel_selected(self) -> None:
        tasks = self.selected_tasks()
        for task in tasks:
            self.runtime.manager.cancel(task.id)
        if tasks:
            self._flash(f"已请求取消 {len(tasks)} 个任务", 5000)

    def skip_selected(self) -> None:
        tasks = self.selected_tasks()
        for task in tasks:
            self.runtime.manager.skip(task.id)
        if tasks:
            self._flash(f"已跳过 {len(tasks)} 个任务", 5000)

    def retry_selected(self) -> None:
        tasks = self.selected_tasks()
        for task in tasks:
            self.runtime.manager.retry(task.id)
        if tasks:
            self._begin_batch()
            self.runtime.manager.resume()
            self.runtime.manager.start()
            self._flash(f"已重新排队 {len(tasks)} 个任务", 5000)

    def _extraction_mode(self, task: Task) -> str:
        extraction = self.runtime.config.extraction
        if extraction.strategy == "single" or extraction.max_parallel <= 1:
            return "单线程"
        archive = task.archive
        if archive is None:
            return "多线程 ×?" if extraction.strategy == "parallel" else "自动"
        files = archive.files
        rest = max(0, len(files) - 1)
        encrypted = any(entry.encrypted for entry in files)
        if archive.solid or not encrypted or rest <= 1:
            return "单线程"
        return f"多线程 ×{min(extraction.max_parallel, rest)}"

    def selected_tasks(self):
        tasks = []
        for index in self.tree.selectionModel().selectedRows():
            task = self.model.task_from_index(index)
            if task is not None:
                tasks.append(task)
        return tasks

    def _can_delete_tasks(self) -> bool:
        if self._batch_started:
            return False
        return not any(task.status in _RUNNING for task in self.model.tasks)

    def delete_selected(self) -> None:
        tasks = self.selected_tasks()
        if not tasks or not self._can_delete_tasks():
            return
        answer = QMessageBox.question(
            self,
            "删除任务",
            f"从列表删除选中的 {len(tasks)} 个任务？\nstate.db 历史不会删除。",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        ids = [task.id for task in tasks]
        manager = self.runtime.manager
        if manager is not None and hasattr(manager, "remove_queued"):
            manager.remove_queued(ids)
        self.model.remove_tasks(ids)
        self.archive_model.set_entries([])
        self.current_label.setText("拖入压缩包/文件夹")
        self._refresh_counts()
        self._flash(f"已从列表删除 {len(tasks)} 个任务", 5000)

    def add_passwords(self) -> None:
        text, ok = QInputDialog.getMultiLineText(
            self,
            "补充临时密码",
            "每行一个密码，按顺序尝试；对所有待密码任务生效：",
        )
        if not ok:
            return
        values = [line.strip() for line in text.splitlines() if line.strip()]
        if not values:
            return
        requeued = self.runtime.manager.requeue_password_failed(values)
        if requeued:
            self._begin_batch()
            self.runtime.manager.resume()
            self.runtime.manager.start()
        self._flash(
            f"已加入 {len(values)} 个临时密码，回填 {len(requeued)} 个任务", 8000
        )

    def copy_error(self) -> None:
        tasks = self.selected_tasks()
        if not tasks or tasks[0].error is None:
            return
        error = tasks[0].error
        QApplication.clipboard().setText(f"[{error.code}] {error.message}")

    def open_output(self) -> None:
        tasks = self.selected_tasks()
        target: Optional[Path] = None
        if tasks:
            candidate = tasks[0].output_root
            if candidate is not None and Path(candidate).is_dir():
                target = Path(candidate)
        if target is None:
            target = Path(self.runtime.output_dir)
            try:
                target.mkdir(parents=True, exist_ok=True)
            except OSError as err:
                QMessageBox.warning(self, "打开输出目录失败", f"{target}\n{err}")
                return
        if not target.exists():
            QMessageBox.warning(self, "打开输出目录失败", f"目录不存在：{target}")
            return
        if QDesktopServices.openUrl(QUrl.fromLocalFile(str(target))):
            return
        # 沙箱/受限环境下 ShellExecute 会失败，甚至拉起 explorer 后 0xc0000142。
        # 不再启动外部进程，直接切到内置结果树。
        self._set_result_root(target)
        self.tabs.setCurrentWidget(self.result_tree)
        self._flash("系统无法打开资源管理器，已切换到内置结果树", 10000)

    def open_settings(self) -> None:
        dialog = SettingsDialog(self.runtime.config, self.runtime.paths.config, self)
        if dialog.exec() == SettingsDialog.DialogCode.Accepted and dialog.saved_config is not None:
            self._apply_config(dialog.saved_config)

    def _apply_config(self, config) -> None:
        live = self.runtime.config
        for section in ("paths", "deletion", "extraction", "filters", "metadata", "renaming", "ui"):
            setattr(live, section, getattr(config, section))
        live.blacklist = list(config.blacklist)
        if getattr(self.runtime, "rename_stage", None) is not None:
            self.runtime.rename_stage.config = live.renaming
        pipeline = getattr(self.runtime, "pipeline", None)
        if pipeline is not None:
            pipeline.config = live
            pipeline.output_root = Path(live.paths.output)
        self.output_edit.setText(str(self.runtime.output_dir))
        self._set_result_root(Path(self.runtime.output_dir))
        metadata = getattr(self.runtime, "metadata", None)
        if metadata is not None:
            metadata.config = live.metadata
            old_client = metadata.client
            metadata.client = DlsiteClient(
                HttpxTransport(
                    proxy=live.metadata.proxy,
                    connect_timeout=live.metadata.connect_timeout,
                    read_timeout=live.metadata.read_timeout,
                )
            )
            close = getattr(old_client, "close", None)
            if callable(close):
                close()
        self._flash("设置已保存，下一批任务生效", 8000)

    def open_passwords(self) -> None:
        dialog = PasswordDialog(
            self.runtime.library,
            self.runtime.temp_passwords,
            self.runtime.store,
            self.runtime.paths.passwords,
            manager=self.runtime.manager,
            parent=self,
        )
        if dialog.exec() == PasswordDialog.DialogCode.Accepted:
            self._flash("密码库已保存", 5000)

    def show_environment_report(self) -> None:
        report = collect_environment_report(self.runtime)
        box = QMessageBox(self)
        box.setWindowTitle("环境诊断")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText("当前进程环境检查结果：")
        box.setDetailedText(report)
        box.setInformativeText(report)
        box.exec()

    def export_diagnostics(self) -> None:
        default = str(Path(self.runtime.paths.root) / "diagnostics.zip")
        path, _ = QFileDialog.getSaveFileName(self, "导出诊断包", default, "ZIP (*.zip)")
        if not path:
            return
        try:
            target = build_diagnostics(
                self.runtime,
                log_text=self.log_view.toPlainText(),
                destination=Path(path),
            )
        except OSError as err:
            QMessageBox.critical(self, "导出诊断包失败", str(err))
            return
        self._flash(f"诊断包已导出：{target}", 10000)

    def show_settings_placeholder(self) -> None:
        QMessageBox.information(self, "设置", "设置页将在 Phase 4 接入。")

    def show_log_tab(self) -> None:
        self.tabs.setCurrentWidget(self.log_view)

    # ---- 右键菜单 ------------------------------------------------------
    def _show_context_menu(self, pos) -> None:
        tasks = self.selected_tasks()
        if not tasks:
            return
        task = tasks[0]
        menu = QMenu(self)
        retry_action = menu.addAction("重试")
        retry_action.setEnabled(self.runtime.manager is not None and task.status in _TERMINAL)
        skip_action = menu.addAction("跳过")
        skip_action.setEnabled(task.status == TaskStatus.QUEUED)
        cancel_action = menu.addAction("取消")
        cancel_action.setEnabled(task.status in _RUNNING or task.status == TaskStatus.QUEUED)
        menu.addSeparator()
        open_action = menu.addAction("打开输出目录")
        copy_action = menu.addAction("复制错误")
        copy_action.setEnabled(task.error is not None)
        log_action = menu.addAction("查看日志")
        menu.addSeparator()
        password_action = menu.addAction("补充密码并重试")
        password_action.setEnabled(task.status == TaskStatus.NEEDS_PASSWORD)
        menu.addSeparator()
        delete_action = menu.addAction("从列表删除选中")
        delete_action.setEnabled(self._can_delete_tasks())

        chosen = menu.exec(self.tree.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if chosen is retry_action:
            self.retry_selected()
        elif chosen is skip_action:
            self.skip_selected()
        elif chosen is cancel_action:
            self.cancel_selected()
        elif chosen is open_action:
            self.open_output()
        elif chosen is copy_action:
            self.copy_error()
        elif chosen is log_action:
            self.show_log_tab()
        elif chosen is password_action:
            self.add_passwords()
        elif chosen is delete_action:
            self.delete_selected()

    # ---- 事件 ----------------------------------------------------------
    def _on_task_event(self, event: TaskEvent) -> None:
        task = event.task
        self.model.add_task(task)
        if task.status == TaskStatus.EXTRACTING:
            self.extract_mode_label.setText("解压：" + self._extraction_mode(task))
        else:
            self.extract_mode_label.setText("")
        if task.parent_id:
            parent_index = self.model.index_for_task(task.parent_id)
            if parent_index.isValid():
                self.tree.expand(parent_index)
        if event.kind != "progress":
            message = f"[{event.kind}] {task.name}"
            if event.message:
                message += f"：{event.message}"
            self.log_view.appendPlainText(message)
            if event.kind in ("done", "needs_attention", "failed"):
                self._flash(message, 8000)
                if task.output_root is not None:
                    self._set_result_root(task.output_root)
            self.current_label.setText(f"当前：{task.name}")
        elif task.current_file:
            speed = f" · {task.speed_mbps:.0f} MB/s" if task.speed_bps > 0 else ""
            self.current_label.setText(f"{task.name}：{task.current_file}{speed}")
        selected = self.selected_tasks()
        if selected and selected[0].id == task.id:
            self._show_task_details(task)
        self._refresh_counts()

    def _show_selected(self, *_args) -> None:
        tasks = self.selected_tasks()
        if not tasks:
            return
        task = tasks[0]
        self._show_task_details(task)
        self._set_result_root(task.output_root or Path(self.runtime.output_dir))

    def _show_task_details(self, task: Task) -> None:
        self.overview_view.setHtml(self._overview_html(task))
        self.archive_model.set_entries(task.archive.entries if task.archive else ())

    def _overview_html(self, task: Task) -> str:
        def esc(value) -> str:
            return html.escape(str(value or ""), quote=False)

        percent = 100 if task.status == TaskStatus.DONE else int(round(task.progress * 100))
        rows = [
            ("来源", str(task.source)),
            ("状态", STATUS_LABELS.get(task.status, task.status.value)),
            ("阶段", STAGE_LABELS.get(task.stage, "") if task.stage else ""),
            ("进度", f"{percent}%"),
        ]
        if task.current_file:
            rows.append(("当前文件", task.current_file))
        if task.speed_bps > 0:
            rows.append(("写入速度", f"{task.speed_mbps:.0f} MB/s"))
        if task.output_root is not None:
            rows.append(("输出目录", str(task.output_root)))
        if task.password:
            rows.append(("密码", task.password))
        if task.archive is not None:
            archive = task.archive
            rows.append(
                (
                    "压缩包",
                    f"{archive.format or '?'} · {len(archive.entries)} 项 · "
                    f"{format_size(archive.total_size)}"
                    + (" · 加密" if archive.encrypted else ""),
                )
            )
        body = "".join(
            f"<tr><th align='left'>{esc(name)}</th><td>{esc(value)}</td></tr>"
            for name, value in rows
        )
        parts = [f"<table cellspacing='4'>{body}</table>"]
        if task.error is not None:
            parts.append(
                "<p><b style='color:#cf222e'>"
                f"{esc(task.error.code)} {esc(task.error.message)}</b></p>"
            )
            if task.error.detail:
                parts.append(f"<p><code>{esc(task.error.detail)}</code></p>")
        if task.operations:
            lines = []
            for operation in task.operations[-20:]:
                detail = operation.get("to") or operation.get("path") or operation.get("message") or ""
                lines.append(
                    f"{esc(operation.get('op', ''))}: {esc(detail)}"
                )
            parts.append("<h4>操作记录（最近 20 条）</h4><pre>" + "\n".join(lines) + "</pre>")
        return "".join(parts)

    def _set_result_root(self, path: Path) -> None:
        path = Path(path)
        if not path.exists():
            return
        self.result_tree.setRootIndex(self.result_model.index(str(path)))

    def _refresh_counts(self) -> None:
        total = len(self.model.tasks)
        done = sum(1 for task in self.model.tasks if task.status == TaskStatus.DONE)
        failed = sum(
            1
            for task in self.model.tasks
            if task.status in (TaskStatus.FAILED, TaskStatus.NEEDS_ATTENTION)
        )
        pending = sum(
            1 for task in self.model.tasks if task.status == TaskStatus.NEEDS_PASSWORD
        )
        text = f"共 {total} · 完成 {done} · 失败/关注 {failed}"
        if pending:
            text += f" · 待密码 {pending}"
        self.count_label.setText(text)

        if total:
            progress = sum(
                1.0 if task.status == TaskStatus.DONE else max(0.0, min(1.0, task.progress))
                for task in self.model.tasks
            ) / total
        else:
            progress = 0.0
        self.overall.setValue(int(round(progress * 100)))
        if hasattr(self, "clear_button"):
            self.clear_button.setEnabled(bool(self.model.tasks))

    # ---- 批次摘要 ------------------------------------------------------
    def _prompt_interrupted(self) -> None:
        tasks = list(getattr(self.runtime, "interrupted", []) or [])
        manager = getattr(self.runtime, "manager", None)
        if not tasks or manager is None:
            return
        box = QMessageBox(self)
        box.setWindowTitle("检测到未完成任务")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(
            f"上次退出时有 {len(tasks)} 个任务尚未完成（可能留下半成品目录）。\n"
            "要恢复这些任务，还是丢弃？"
        )
        box.setDetailedText("\n".join(f"{task.name}：{task.stage.value if task.stage else '未知阶段'}" for task in tasks[:20]))
        restore_button = box.addButton("恢复全部", QMessageBox.ButtonRole.ActionRole)
        discard_button = box.addButton("丢弃", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("稍后", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        self.runtime.interrupted = []
        if clicked is restore_button:
            requeued = manager.requeue_interrupted()
            if requeued:
                self._begin_batch()
                manager.start()
                self.run_state_label.setText("运行中")
                self._flash(f"已恢复 {len(requeued)} 个中断任务", 8000)
        elif clicked is discard_button:
            discarded = manager.discard_interrupted()
            self._flash(f"已丢弃 {len(discarded)} 个中断任务", 8000)

    def _check_batch_done(self) -> None:
        if not self._batch_started or self._batch_finished:
            return
        manager = self.runtime.manager
        if manager is None or not manager.is_idle():
            return
        self._batch_finished = True
        self._batch_started = False
        # 完成后暂停队列：新拖入的任务必须再点“开始”，避免自动跑。
        manager.pause()
        self.run_state_label.setText("已完成")
        self.pause_button.setText("暂停")
        if self.show_batch_summary:
            self._show_summary()

    def _summary_text(self) -> str:
        tasks = self.model.tasks
        done = [task for task in tasks if task.status == TaskStatus.DONE]
        failed = [
            task for task in tasks if task.status in (TaskStatus.FAILED, TaskStatus.NEEDS_ATTENTION)
        ]
        pending = [task for task in tasks if task.status == TaskStatus.NEEDS_PASSWORD]
        skipped = [task for task in tasks if task.status in (TaskStatus.SKIPPED, TaskStatus.CANCELLED)]
        elapsed = 0.0
        if self._batch_started_at is not None:
            elapsed = time.monotonic() - self._batch_started_at
        lines = [
            f"共 {len(tasks)} 个任务，耗时 {elapsed:.0f} 秒",
            f"完成 {len(done)} · 失败/关注 {len(failed)} · 待密码 {len(pending)} · 跳过/取消 {len(skipped)}",
        ]
        if failed:
            lines.append("")
            lines.append("失败：")
            for task in failed[:10]:
                reason = task.error.message if task.error else ""
                lines.append(f"  {task.name}：{reason}")
            if len(failed) > 10:
                lines.append(f"  …另有 {len(failed) - 10} 个")
        return "\n".join(lines)

    def _show_summary(self) -> None:
        box = QMessageBox(self)
        box.setWindowTitle("批次完成")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(self._summary_text())
        password_button = None
        if any(task.status == TaskStatus.NEEDS_PASSWORD for task in self.model.tasks):
            password_button = box.addButton(
                "补充密码并重试全部", QMessageBox.ButtonRole.ActionRole
            )
        box.addButton(QMessageBox.StandardButton.Ok)
        box.exec()
        if password_button is not None and box.clickedButton() is password_button:
            self.add_passwords()

    # ---- 拖拽/关闭 -----------------------------------------------------
    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        self.add_paths([path for path in paths if path])
        event.acceptProposedAction()

    def closeEvent(self, event) -> None:
        manager = getattr(self.runtime, "manager", None)
        if manager is not None:
            manager.shutdown(wait=False)
            # 防止 app 退出时 Runtime.close() 再 join 一次阻塞 GUI
            try:
                self.runtime.manager = None
            except AttributeError:
                pass
        event.accept()
