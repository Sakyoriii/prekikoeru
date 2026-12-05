"""V2.1 界面冒烟：起本地引擎、取单文件页面，确认新设置字段已打进 UI。

不需要 WebView / 浏览器；只验证「页面能被引擎发出来」+「snapshot 字段对得上」。
用法：python scripts/v21_ui_smoke.py
"""

from __future__ import annotations

import json
import socket
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.runtime import Runtime  # noqa: E402
from prekikoeru.engine.server import EngineServer  # noqa: E402
from prekikoeru.engine.service import EngineService  # noqa: E402


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def main() -> int:
    ui = ROOT / "web" / "dist" / "index.html"
    if not ui.is_file():
        print(f"缺少前端产物：{ui}", file=sys.stderr)
        return 2
    token = "smoke-token"
    port = free_port()
    with tempfile.TemporaryDirectory() as tmp:
        runtime = Runtime.create(root=Path(tmp) / "data", need_sevenzip=False)
        server = EngineServer(
            EngineService(runtime), token=token, port=port, ui_path=ui
        )
        try:
            server.start()
            base = server.base_url
            html = urllib.request.urlopen(f"{base}/?t={token}", timeout=10).read().decode("utf-8")
            for label in (
                "任务并发 N",
                "全局 7z 上限 M",
                "按包结构分类解压",
                "ST 并行上限",
                "IO 并行上限",
                "并行解压（按条目拆分）",
                "平均条目大小阈值",
                "加密包也按条目并行",
                "解压方式",
            ):
                if label not in html:
                    print(f"FAIL 页面缺少设置字段：{label}", file=sys.stderr)
                    return 1
            snapshot = json.load(
                urllib.request.urlopen(f"{base}/api/snapshot?t={token}", timeout=10)
            )
            settings = snapshot["settings"]
            expected = {
                "taskWorkers": 2,
                "globalLimit": 6,
                "classification": True,
                "mtExclusive": True,
                "stParallel": 6,
                "ioParallel": 6,
                "mmtMt": "default",
                "mmtSt": "default",
                "parallelEncrypted": True,
                "avgFileMb": 4.0,
            }
            for key, value in expected.items():
                if settings.get(key) != value:
                    print(f"FAIL snapshot.settings.{key}={settings.get(key)!r}，应为 {value!r}", file=sys.stderr)
                    return 1
            print(f"OK 页面 {len(html)} bytes；snapshot 新字段 = {expected}")
            return 0
        finally:
            server.stop()
            runtime.close()


if __name__ == "__main__":
    sys.exit(main())
