from __future__ import annotations

from PySide6.QtWidgets import (
    QApplication,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionProgressBar,
)

from prekikoeru.ui.models import TaskTableModel


class ProgressDelegate(QStyledItemDelegate):
    """行内进度条绘制，不额外创建控件。"""

    def paint(self, painter, option, index) -> None:
        value = index.data(TaskTableModel.ProgressRole)
        if value is None:
            super().paint(painter, option, index)
            return
        progress = QStyleOptionProgressBar()
        progress.rect = option.rect.adjusted(2, 3, -2, -3)
        progress.minimum = 0
        progress.maximum = 100
        progress.progress = int(value)
        progress.text = f"{int(value)}%"
        progress.textVisible = True
        QApplication.style().drawControl(
            QStyle.ControlElement.CE_ProgressBar, progress, painter
        )
