from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from prekikoeru.app.runtime import Runtime
from prekikoeru.core.config import ConfigError
from prekikoeru.infra.sevenzip.errors import SevenZipNotFound
from prekikoeru.ui.main_window import EventBridge, MainWindow


def _icon_path() -> Optional[Path]:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        path = Path(meipass) / "packaging" / "icon.ico"
        return path if path.is_file() else None
    current = Path(__file__).resolve()
    for parent in current.parents:
        path = parent / "packaging" / "icon.ico"
        if path.is_file():
            return path
    return None


def _parse_app_args(argv: List[str]):
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--root", type=str, default=None, help="数据目录")
    parser.add_argument("--config", type=str, default=None, help="配置文件")
    parser.add_argument("--portable", action="store_true", help="使用程序目录下的 data/")
    args, unknown = parser.parse_known_args(argv)
    return args, unknown


def main(argv: Optional[List[str]] = None) -> int:
    raw_args = list(argv) if argv is not None else sys.argv[1:]
    args, qt_args = _parse_app_args(raw_args)
    app = QApplication([sys.argv[0], *qt_args])
    icon = _icon_path()
    if icon is not None:
        app.setWindowIcon(QIcon(str(icon)))
    bridge = EventBridge()
    try:
        runtime = Runtime.create(
            root=args.root,
            config_path=args.config,
            portable=args.portable,
            on_event=bridge.task_event.emit,
        )
    except (ConfigError, SevenZipNotFound, OSError) as err:
        QMessageBox.critical(
            None,
            "prekikoeru 启动失败",
            f"{err}\n\n数据目录不可写时，可用 --root <可写目录> 指定。",
        )
        return 1
    window = MainWindow(runtime, bridge)
    window.show()
    if runtime.data_root_fallback:
        failed, chosen, reason = runtime.data_root_fallback
        QMessageBox.warning(
            window,
            "数据目录已回退",
            f"默认数据目录不可写：\n{failed}\n\n"
            f"已改用：\n{chosen}\n\n原因：{reason}",
        )
    try:
        return app.exec()
    finally:
        runtime.close()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
