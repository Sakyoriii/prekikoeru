from __future__ import annotations

from typing import Dict, List, Optional, Sequence

from PySide6.QtCore import QAbstractItemModel, QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QColor, QFont

from prekikoeru.core.models import ArchiveEntry
from prekikoeru.core.tasks import Stage, Task, TaskStatus

STATUS_COLORS = {
    TaskStatus.DONE: QColor("#1a7f37"),
    TaskStatus.FAILED: QColor("#cf222e"),
    TaskStatus.NEEDS_PASSWORD: QColor("#bc4c00"),
    TaskStatus.NEEDS_ATTENTION: QColor("#8250df"),
    TaskStatus.CANCELLED: QColor("#6e7781"),
    TaskStatus.SKIPPED: QColor("#6e7781"),
}


def format_size(size: int) -> str:
    value = float(max(0, size))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def operation_counts(task: Task) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for operation in task.operations:
        name = str(operation.get("op") or "")
        counts[name] = counts.get(name, 0) + 1
    return counts


def operation_summary(task: Task) -> str:
    counts = operation_counts(task)
    if not counts:
        return ""
    parts: List[str] = []
    if counts.get("unnest"):
        parts.append("去套娃")
    if counts.get("insert_rj"):
        parts.append("补RJ")
    if counts.get("filter"):
        parts.append(f"过滤 {counts['filter']}")
    if counts.get("nested"):
        parts.append(f"嵌套 {counts['nested']}")
    if counts.get("rename_root") or counts.get("rename"):
        parts.append("重命名")
    if counts.get("warning"):
        parts.append(f"警告 {counts['warning']}")
    return " · ".join(parts)


def operation_color(task: Task) -> Optional[QColor]:
    counts = operation_counts(task)
    if counts.get("filter"):
        return QColor("#cf222e")
    if counts.get("warning"):
        return QColor("#bc4c00")
    if counts.get("rename_root") or counts.get("rename"):
        return QColor("#8250df")
    if counts.get("unnest") or counts.get("insert_rj") or counts.get("nested"):
        return QColor("#0969da")
    return None


def operation_tooltip(task: Task) -> str:
    lines = []
    for operation in task.operations[-12:]:
        name = operation.get("op", "")
        detail = operation.get("to") or operation.get("path") or operation.get("message") or ""
        rule = operation.get("rule")
        if rule:
            detail = f"{rule} -> {detail}"
        lines.append(f"{name}: {detail}")
    return "\n".join(lines)

STATUS_LABELS = {
    TaskStatus.QUEUED: "排队",
    TaskStatus.PROBING: "探测",
    TaskStatus.EXTRACTING: "解压",
    TaskStatus.NEEDS_PASSWORD: "待密码",
    TaskStatus.UNNESTING: "去套娃",
    TaskStatus.SCANNING: "扫描内层",
    TaskStatus.INSERT_RJ: "补 RJ",
    TaskStatus.FILTERING: "过滤",
    TaskStatus.RENAMING: "重命名",
    TaskStatus.NEEDS_ATTENTION: "需关注",
    TaskStatus.DONE: "完成",
    TaskStatus.SKIPPED: "跳过",
    TaskStatus.FAILED: "失败",
    TaskStatus.CANCELLED: "取消",
}

STAGE_LABELS = {
    Stage.PROBE: "探测",
    Stage.EXTRACT: "解压",
    Stage.UNNEST: "去套娃",
    Stage.SCAN: "扫描",
    Stage.INSERT_RJ: "补 RJ",
    Stage.FILTER: "过滤",
    Stage.RENAME: "重命名",
}


class TaskTableModel(QAbstractItemModel):
    COLUMNS = ("状态", "名称", "阶段", "进度", "操作")
    COL_STATUS, COL_NAME, COL_STAGE, COL_PROGRESS, COL_OPERATIONS = range(5)
    ProgressRole = int(Qt.ItemDataRole.UserRole) + 1
    TaskIdRole = int(Qt.ItemDataRole.UserRole) + 2

    def __init__(self, parent=None):
        super().__init__(parent)
        self.tasks: List[Task] = []
        self._by_id: Dict[str, Task] = {}
        self._children: Dict[Optional[str], List[str]] = {None: []}

    # ---- Qt model API --------------------------------------------------
    def rowCount(self, parent=QModelIndex()) -> int:
        if parent.column() > 0:
            return 0
        task_id = parent.internalPointer() if parent.isValid() else None
        return len(self._children.get(task_id, ()))

    def columnCount(self, parent=QModelIndex()) -> int:
        return len(self.COLUMNS)

    def index(self, row: int, column: int, parent=QModelIndex()) -> QModelIndex:
        if not self.hasIndex(row, column, parent):
            return QModelIndex()
        parent_id = parent.internalPointer() if parent.isValid() else None
        task_id = self._children.get(parent_id, [])[row]
        return self.createIndex(row, column, task_id)

    def parent(self, index: QModelIndex) -> QModelIndex:
        if not index.isValid():
            return QModelIndex()
        task = self._by_id.get(index.internalPointer())
        if task is None or not task.parent_id:
            return QModelIndex()
        parent_id = task.parent_id
        if parent_id not in self._by_id:
            return QModelIndex()
        parent_task = self._by_id[parent_id]
        grandparent = parent_task.parent_id if parent_task.parent_id in self._by_id else None
        siblings = self._children.get(grandparent, [])
        try:
            row = siblings.index(parent_id)
        except ValueError:
            return QModelIndex()
        return self.createIndex(row, 0, parent_id)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Horizontal:
            return self.COLUMNS[section]
        return ""

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        task = self.task_from_index(index)
        if task is None:
            return None
        column = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            if column == self.COL_STATUS:
                return STATUS_LABELS.get(task.status, task.status.value)
            if column == self.COL_NAME:
                return task.name or task.source.name
            if column == self.COL_STAGE:
                return STAGE_LABELS.get(task.stage, "") if task.stage else ""
            if column == self.COL_PROGRESS:
                return f"{self._percent(task)}%"
            if column == self.COL_OPERATIONS:
                return operation_summary(task)
        if role == self.ProgressRole and column == self.COL_PROGRESS:
            return self._percent(task)
        if role == self.TaskIdRole:
            return task.id
        if role == Qt.ItemDataRole.ForegroundRole:
            if column == self.COL_OPERATIONS:
                marker = operation_color(task)
                if marker is not None:
                    return marker
            return STATUS_COLORS.get(task.status)
        if role == Qt.ItemDataRole.FontRole and column == self.COL_NAME:
            counts = operation_counts(task)
            if counts.get("rename_root") or counts.get("rename"):
                font = QFont()
                font.setBold(True)
                return font
        if role == Qt.ItemDataRole.ToolTipRole:
            if column == self.COL_OPERATIONS and task.operations:
                return operation_tooltip(task)
            if task.error is not None:
                return f"[{task.error.code}] {task.error.message}"
            return str(task.source)
        return None

    def flags(self, index):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

    # ---- helpers -------------------------------------------------------
    @staticmethod
    def _percent(task: Task) -> int:
        value = 100 if task.status == TaskStatus.DONE else int(round(max(0.0, min(1.0, task.progress)) * 100))
        return max(0, min(100, value))

    def task_from_index(self, index: QModelIndex) -> Optional[Task]:
        if not index.isValid():
            return None
        return self._by_id.get(index.internalPointer())

    def index_for_task(self, task_id: str, column: int = 0) -> QModelIndex:
        task = self._by_id.get(task_id)
        if task is None:
            return QModelIndex()
        parent_id = task.parent_id if task.parent_id in self._by_id else None
        siblings = self._children.get(parent_id, [])
        try:
            row = siblings.index(task_id)
        except ValueError:
            return QModelIndex()
        parent_index = self.index_for_task(parent_id) if parent_id is not None else QModelIndex()
        return self.createIndex(row, column, task_id)

    def add_task(self, task: Task) -> int:
        existing = self._by_id.get(task.id)
        if existing is not None:
            index = self.tasks.index(existing)
            self.tasks[index] = task
            self._by_id[task.id] = task
            self._emit_row(task.id)
            return index
        parent_id = task.parent_id if task.parent_id in self._by_id else None
        siblings = self._children.setdefault(parent_id, [])
        row = len(siblings)
        parent_index = self.index_for_task(parent_id) if parent_id is not None else QModelIndex()
        self.beginInsertRows(parent_index, row, row)
        self.tasks.append(task)
        self._by_id[task.id] = task
        siblings.append(task.id)
        self._children.setdefault(task.id, [])
        self.endInsertRows()
        return row

    def remove_tasks(self, task_ids: Sequence[str]) -> None:
        remove = set(task_ids)
        changed = True
        while changed:
            changed = False
            for task in self.tasks:
                if task.id in remove:
                    for child_id in self._children.get(task.id, ()):
                        if child_id not in remove:
                            remove.add(child_id)
                            changed = True
        if not remove:
            return
        self.beginResetModel()
        self.tasks = [task for task in self.tasks if task.id not in remove]
        self._by_id = {task.id: task for task in self.tasks}
        self._children = {None: []}
        for task in self.tasks:
            parent_id = task.parent_id if task.parent_id in self._by_id else None
            self._children.setdefault(parent_id, []).append(task.id)
            self._children.setdefault(task.id, [])
        self.endResetModel()

    def task_at(self, row: int) -> Optional[Task]:
        if 0 <= row < len(self.tasks):
            return self.tasks[row]
        return None

    def task_by_id(self, task_id: str) -> Optional[Task]:
        return self._by_id.get(task_id)

    def reset_tasks(self) -> None:
        self.beginResetModel()
        self.tasks = []
        self._by_id = {}
        self._children = {None: []}
        self.endResetModel()

    def _emit_row(self, task_id: str) -> None:
        left = self.index_for_task(task_id, 0)
        right = self.index_for_task(task_id, self.COL_OPERATIONS)
        if left.isValid() and right.isValid():
            self.dataChanged.emit(left, right)


class ArchiveEntryModel(QAbstractTableModel):
    COLUMNS = ("路径", "大小", "加密")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.entries: Sequence[ArchiveEntry] = []

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.entries)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.COLUMNS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Horizontal:
            return self.COLUMNS[section]
        return section + 1

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self.entries):
            return None
        entry = self.entries[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            if index.column() == 0:
                return entry.path
            if index.column() == 1:
                return format_size(entry.size)
            if index.column() == 2:
                return "是" if entry.encrypted else ""
        if role == Qt.ItemDataRole.TextAlignmentRole and index.column() == 1:
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        return None

    def set_entries(self, entries: Sequence[ArchiveEntry]) -> None:
        self.beginResetModel()
        self.entries = list(entries or ())
        self.endResetModel()
