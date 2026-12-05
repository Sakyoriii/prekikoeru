"""把 uvicorn 跑在后台线程里：固定 127.0.0.1:8765，端口被占就报错退出。"""

from __future__ import annotations

import secrets
import socket
import threading
import time
from typing import Any, Optional

import uvicorn

from prekikoeru.engine.api import create_app
from prekikoeru.engine.service import EngineService

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765


def _pid_on_port(port: int) -> Optional[int]:
    """谁占着这个端口。查不到就返回 None；不引入 psutil，直接问 netstat。"""
    import re
    import subprocess

    try:
        out = subprocess.run(
            ["netstat", "-ano", "-p", "TCP"],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    pattern = re.compile(rf":{port}\s+\S+\s+LISTENING\s+(\d+)")
    for line in out.splitlines():
        found = pattern.search(line)
        if found:
            return int(found.group(1))
    return None


def _process_name(pid: int) -> str:
    import subprocess

    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    first = out.strip().splitlines()[0] if out.strip() else ""
    return first.split(",")[0].strip('"') if first.startswith('"') else ""


class EnginePortInUse(RuntimeError):
    def __init__(self, host: str, port: int) -> None:
        pid = _pid_on_port(port)
        who = f"（PID {pid}"
        name = _process_name(pid) if pid else ""
        if name:
            who += f" {name}"
        who += "）" if pid else ""
        super().__init__(
            f"端口 {host}:{port} 已被占用{who}，无法启动引擎。"
            f"结束那个进程，或用 --port 换一个端口。"
        )
        self.host = host
        self.port = port
        self.pid = pid


def _assert_port_free(host: str, port: int) -> None:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind((host, port))
    except OSError as err:
        raise EnginePortInUse(host, port) from err
    finally:
        probe.close()


class EngineServer:
    """线程内的 uvicorn；start() 返回后即可访问。"""

    def __init__(
        self,
        service: EngineService,
        *,
        token: Optional[str] = None,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        ui_path: Optional[Any] = None,
    ) -> None:
        self.service = service
        self.host = host
        self.port = port
        self.ui_path = ui_path
        self.token = token or secrets.token_urlsafe(24)
        self._server: Optional[uvicorn.Server] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def running(self) -> bool:
        return bool(self._server is not None and self._server.started)

    def start(self, timeout: float = 10.0) -> "EngineServer":
        if self.running:
            return self
        _assert_port_free(self.host, self.port)
        app = create_app(self.service, self.token, self.ui_path)
        config = uvicorn.Config(
            app,
            host=self.host,
            port=self.port,
            log_level="warning",
            access_log=False,
            lifespan="off",
        )
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, name="prekikoeru-engine", daemon=True)
        thread.start()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if server.started:
                self._server, self._thread = server, thread
                return self
            if not thread.is_alive():
                break
            time.sleep(0.05)
        raise RuntimeError("引擎启动超时")

    def stop(self, timeout: float = 5.0) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout)
        self._server = None
        self._thread = None

    def __enter__(self) -> "EngineServer":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.stop()


def _default_ui() -> Optional[Any]:
    """仓库里构建好的单文件界面；找不到就只跑 API。"""
    from pathlib import Path

    here = Path(__file__).resolve()
    for base in here.parents:
        candidate = base / "web" / "dist" / "index.html"
        if candidate.is_file():
            return candidate
    return None


def main(argv: Optional[Any] = None) -> int:  # pragma: no cover - 手工冒烟用
    import argparse
    from pathlib import Path

    from prekikoeru.app.runtime import Runtime

    parser = argparse.ArgumentParser(description="启动本地引擎（给 Web 界面用）")
    parser.add_argument("--root", type=Path, default=None, help="数据根目录")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--token", default=None)
    parser.add_argument("--ui", type=Path, default=None, help="单文件界面（默认自动找 web/dist/index.html）")
    args = parser.parse_args(argv)

    try:
        runtime = Runtime.create(root=args.root)
    except Exception as err:  # noqa: BLE001 - 起不来就给人话
        print(f"引擎启动失败：{err}")
        return 1
    service = EngineService(runtime).attach()
    ui = args.ui or _default_ui()
    server = EngineServer(service, token=args.token, port=args.port, ui_path=ui)
    try:
        server.start()
    except EnginePortInUse as err:
        print(err)
        return 2
    print(f"engine: {server.base_url}")
    print(f"token : {server.token}")
    print(f"页面  : {server.base_url}/?t={server.token}" if ui else "页面  : （未找到 web/dist/index.html，只提供 API）")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        server.stop()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
