"""桌面外壳：起本地引擎，用一个原生窗口打开它发的页面。

为什么不是 pywebview 直接加载 dist/index.html：`file://` 页面 fetch
`http://127.0.0.1` 会被浏览器拦掉（PNA），只能一直退回演示模式。
让引擎自己发页面，页面和 API 同源，拖拽选文件也走桥，最省事。
"""

from __future__ import annotations

import argparse
import os
import secrets
import socket
import sys
import threading
from pathlib import Path
from typing import Any, List, Optional

# pywebview 用的 WinForms（.NET Framework 4.8）才是带 ContextMenu 的那套；
# 走 CoreCLR 会在 import 阶段就 TypeLoadException，所以钉死 netfx。
os.environ.setdefault("PYTHONNET_RUNTIME", "netfx")
# 程序放在网络盘/可移动盘时，.NET Framework 默认拒绝加载「远程」程序集
# （表现为 "Failed to resolve Python.Runtime.Loader.Initialize"）。
os.environ.setdefault("COMPLUS_LoadFromRemoteSources", "1")

import webview  # noqa: E402  （必须在 env 之后导入）

from prekikoeru.app.runtime import Runtime
from prekikoeru.engine.server import DEFAULT_PORT, EnginePortInUse, EngineServer
from prekikoeru.engine.service import EngineService


def find_icon() -> Optional[Path]:
    """窗口/任务栏图标：打包后在 _internal/packaging/icon.ico，开发时在仓库 packaging。"""
    candidates = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "packaging" / "icon.ico")
        candidates.append(Path(sys.executable).resolve().parent / "packaging" / "icon.ico")
    else:
        candidates.append(Path(__file__).resolve().parents[3] / "packaging" / "icon.ico")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def find_ui() -> Optional[Path]:
    """打包后在 exe 同级 ui/index.html；开发时在仓库 web/dist/index.html。"""
    if getattr(sys, "frozen", False):
        base = Path(sys.executable).resolve().parent
    else:
        base = Path(__file__).resolve().parents[3]
    for candidate in (
        base / "ui" / "index.html",
        base / "web" / "dist" / "index.html",
        base.parent / "web" / "dist" / "index.html",  # 开发时前端在仓库外的工作区里
    ):
        if candidate.is_file():
            return candidate
    return None


class Bridge:
    """只暴露给页面的三个方法。

    pywebview 会递归遍历 js_api 的属性并逐个做 ``==`` 比较，直接把 Shell 交出去
    会走到 engine 里的 httpx 对象上，炸出 "'Shell' object is not iterable"。
    """

    def __init__(self, shell: "Shell") -> None:
        self.__shell = shell

    def pick_files(self) -> List[str]:
        return self.__shell.pick_files()

    def pick_folder(self) -> Optional[str]:
        return self.__shell.pick_folder()

    def open_path(self, path: str) -> bool:
        return self.__shell.open_path(path)

    def export_settings(self, text: str) -> Optional[str]:
        return self.__shell.export_settings(text)

    def import_settings(self) -> Optional[str]:
        return self.__shell.import_settings()


class Shell:
    """窗口 + 引擎的生命周期；对页面暴露三个方法。"""

    def __init__(
        self,
        root: Optional[Path] = None,
        port: int = DEFAULT_PORT,
        debug: bool = False,
        smoke: float = 0.0,
        token: Optional[str] = None,
        drop_test: Optional[Path] = None,
        ui_path: Optional[Path] = None,
    ) -> None:
        self.root = root
        self.port = port
        self.debug = debug
        self.smoke = smoke
        self.ui_path = Path(ui_path) if ui_path is not None else None
        # 固定 token 只为联调/冒烟方便；正常启动每次随机，不落盘。
        self.token = token or secrets.token_urlsafe(24)
        # 冒烟用：不靠真拖拽，直接把一条「drop 事件」喂给处理函数
        self.drop_test = drop_test
        self.window: Optional[webview.Window] = None
        self.server: Optional[EngineServer] = None
        self.runtime = None
        self._closing = threading.Event()

    # ---- 页面能调到的 -------------------------------------------------
    def pick_files(self) -> List[str]:
        if self.window is None:
            return []
        picked = self.window.create_file_dialog(
            webview.OPEN_DIALOG,
            allow_multiple=True,
            file_types=("压缩包 (*.zip;*.7z;*.rar)", "所有文件 (*.*)"),
        )
        return list(picked or [])

    def pick_folder(self) -> Optional[str]:
        if self.window is None:
            return None
        picked = self.window.create_file_dialog(webview.FOLDER_DIALOG)
        if not picked:
            return None
        return picked[0] if isinstance(picked, (list, tuple)) else str(picked)

    def open_path(self, path: str) -> bool:
        import os
        import subprocess

        target = Path(path)
        if not target.exists():
            return False
        if target.is_dir():
            os.startfile(str(target))  # noqa: S606 - Windows 打开资源管理器
            return True
        subprocess.Popen(["explorer", "/select,", str(target)])  # noqa: S603,S607
        return True

    # ---- 设置的导入导出 ------------------------------------------------
    def export_settings(self, text: str) -> Optional[str]:
        """弹保存框，把设置 YAML 写到用户选的位置；取消返回 None。"""
        assert self.window is not None
        path = self.window.create_file_dialog(
            webview.SAVE_DIALOG,
            save_filename="prekikoeru-settings.yaml",
            file_types=("YAML 文件 (*.yaml;*.yml)", "JSON 文件 (*.json)", "所有文件 (*.*)"),
        )
        if not path:
            return None
        target = Path(path if isinstance(path, str) else path[0])
        target.write_text(text, encoding="utf-8")
        return str(target)

    def import_settings(self) -> Optional[str]:
        """弹打开框，把用户选的设置 YAML/JSON 读回页面；取消返回 None。"""
        assert self.window is not None
        picked = self.window.create_file_dialog(
            webview.OPEN_DIALOG,
            allow_multiple=False,
            file_types=("设置文件 (*.yaml;*.yml;*.json)", "所有文件 (*.*)"),
        )
        if not picked:
            return None
        source = Path(picked if isinstance(picked, str) else picked[0])
        return source.read_text(encoding="utf-8")

    # ---- 拖拽入队（只入队，不自动开跑）--------------------------------
    def bind_drop(self) -> None:
        """把窗口 body 的 drop 事件接到引擎。

        pywebview 只有在 DOM 事件回调里才会回填 file['pywebviewFullPath']
        （见 webview/util.py 的 pywebviewEventHandler），所以必须走 dom API，
        页面里自己写的 drop 监听拿不到路径。
        """
        if self.window is None:
            return
        try:
            # 不拦截浏览器默认行为的话，WebView2 会把拖进来的文件交给系统「打开」：
            # .001 可能被 7-Zip 认领并弹「Unsupported command」，.002/.003 直接弹
            # 「选择打开方式」。dragover 必须也 preventDefault，页面才算合法放置目标。
            self.window.evaluate_js(
                "(() => {"
                "  if (window.__pkDropGuard) return;"
                "  window.__pkDropGuard = true;"
                "  const isFiles = (e) => e.dataTransfer"
                "    && Array.prototype.indexOf.call(e.dataTransfer.types, 'Files') >= 0;"
                "  window.addEventListener('dragover', (e) => { if (isFiles(e)) e.preventDefault(); }, true);"
                "  window.addEventListener('drop', (e) => { if (isFiles(e)) e.preventDefault(); }, true);"
                "})()"
            )
            from webview.dom import DOMEventHandler

            self.window.dom.body.on(
                "drop", DOMEventHandler(self.on_drop, prevent_default=True)
            )
        except Exception as err:  # noqa: BLE001
            print(f"[drop] 绑定失败：{err}")

    def on_drop(self, event: Any) -> None:
        files = ((event or {}).get("dataTransfer") or {}).get("files") or []
        paths = [f.get("pywebviewFullPath") for f in files if f.get("pywebviewFullPath")]
        if not paths or self.server is None:
            return
        try:
            result = self.server.service.add_tasks(paths)
            print(f"[drop] 入队 {len(result['ids'])} 个，跳过 {len(result['skipped'])} 个")
        except Exception as err:  # noqa: BLE001
            print(f"[drop] 入队失败：{err}")

    # ---- 生命周期 ------------------------------------------------------
    def run(self) -> int:
        # 关于页的仓库链接用 target="_blank"；明确交给系统浏览器，
        # 避免在应用窗口内导航走、把设置页弄丢。
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
        ui = self.ui_path or find_ui()
        icon = find_icon()
        if ui is None:
            self._fail("找不到界面文件（web/dist/index.html 或 ui/index.html）")
            return 1
        try:
            runtime = Runtime.create(root=self.root)
        except Exception as err:  # noqa: BLE001
            self._fail(f"启动失败：{err}")
            return 1
        self.runtime = runtime

        service = EngineService(runtime).attach()
        self.server = EngineServer(service, token=self.token, port=self.port, ui_path=ui)
        try:
            self.server.start()
        except EnginePortInUse:
            self._fail(
                f"端口 {self.port} 已被占用。\n"
                "如果是本程序的另一个窗口，直接用它；否则关掉占用端口的程序再开。"
            )
            self._shutdown()
            return 2
        except Exception as err:  # noqa: BLE001
            self._fail(f"引擎启动失败：{err}")
            self._shutdown()
            return 1

        url = f"{self.server.base_url}/?t={self.server.token}"
        self.window = webview.create_window(
            "prekikoeru",
            url,
            width=1280,
            height=800,
            min_size=(980, 640),
            js_api=Bridge(self),
        )
        events = getattr(self.window, "events", None)  # pywebview 4+ 才有
        if events is not None and hasattr(events, "loaded"):
            events.loaded += self.bind_drop
        if events is not None and hasattr(events, "closed"):
            events.closed += self._on_closed
        if self.smoke > 0:  # 冒烟：窗口开几秒自己关，用来验证打包后能起来
            def _close_later() -> None:
                import time

                if self.drop_test is not None:
                    time.sleep(1.0)
                    self.on_drop(
                        {
                            "dataTransfer": {
                                "files": [
                                    {
                                        "name": self.drop_test.name,
                                        "pywebviewFullPath": str(self.drop_test),
                                    }
                                ]
                            }
                        }
                    )
                    time.sleep(1.0)
                    try:
                        print(f"[drop] session={self.server.service.session()['state']}")
                    except Exception as err:  # noqa: BLE001
                        print(f"[drop] 读 session 失败：{err}")
                time.sleep(max(1.0, self.smoke - 2.0))
                try:
                    info = self.window.evaluate_js(
                        "document.querySelectorAll('.row').length + ' rows | ' + location.search"
                        " + ' | demo:' + (document.body.innerText.includes('演示模式') ? 'yes' : 'no')"
                        " + ' | drop-guard:' + (window.__pkDropGuard ? 'on' : 'off')"
                    )
                    print(f"[smoke] {info}")
                except Exception as err:  # noqa: BLE001
                    print(f"[smoke] 读页面失败：{err}")
                log = os.environ.get("PK_SMOKE_LOG")
                if log:
                    try:
                        Path(log).write_text(str(info), encoding="utf-8")
                    except Exception:  # noqa: BLE001
                        pass
                try:
                    self.window.destroy()
                except Exception:  # noqa: BLE001
                    pass

            webview.start(
                debug=self.debug,
                func=_close_later,
                icon=str(icon) if icon is not None else None,
            )
        else:
            webview.start(
                debug=self.debug,
                icon=str(icon) if icon is not None else None,
            )
        self._shutdown()
        return 0

    def _on_closed(self) -> None:
        self._closing.set()

    def _shutdown(self) -> None:
        """关窗收尾：清掉已结束/排队/在途任务，保留待补密码与待关注（含父链）供下次启动恢复。

        顺序很重要：先用 clear_tasks 取消并清理非保留项，再停 HTTP，最后 Runtime.close()
        让 manager.shutdown() 回收 worker；否则运行中的 worker 会把已删的行再
        upsert 回来，还可能留下仍在写盘的 7z 子进程。
        """
        server = self.server
        self.server = None
        if server is not None:
            try:
                removed = server.service.clear_tasks(
                    all_tasks=True, preserve_actionable=True
                )
                if removed:
                    print(f"[shutdown] 清掉 {removed} 条任务记录", file=sys.stderr)
            except Exception as err:  # noqa: BLE001 - 清理失败不能挡住退出
                print(f"[shutdown] 清空任务列表失败：{err}", file=sys.stderr)
            try:
                server.stop()
            except Exception as err:  # noqa: BLE001
                print(f"[shutdown] 停引擎失败：{err}", file=sys.stderr)

        runtime = self.runtime
        self.runtime = None
        if runtime is not None:
            try:
                runtime.close()
            except Exception as err:  # noqa: BLE001 - 关窗清理失败不能挡住退出
                print(f"[shutdown] 关闭运行时失败：{err}", file=sys.stderr)

    def _fail(self, message: str) -> None:
        print(message, file=sys.stderr)
        try:
            webview.create_window("prekikoeru", html=f"<pre style='font:14px/1.6 sans-serif;padding:24px'>{message}</pre>")
            webview.start()
        except Exception:  # noqa: BLE001 - 连窗口都起不来就只打印
            pass


def _free_port(preferred: int) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", preferred))
            return preferred
        except OSError:
            pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def main(argv: Optional[Any] = None) -> int:  # pragma: no cover - 手工冒烟
    parser = argparse.ArgumentParser(description="prekikoeru 桌面版")
    parser.add_argument("--root", type=Path, default=None, help="数据根目录")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--debug", action="store_true", help="打开 WebView 的开发者工具")
    parser.add_argument("--free-port", action="store_true", help="端口被占时自动换一个")
    parser.add_argument("--smoke", type=float, default=0.0, help="冒烟：开窗 N 秒后自动关闭")
    parser.add_argument("--token", default=None, help="固定访问 token（默认随机，仅联调用）")
    parser.add_argument("--drop-test", type=Path, default=None, help="冒烟：模拟拖入这个文件")
    parser.add_argument("--ui", type=Path, default=None, help="单文件界面（默认自动找 web/dist/index.html）")
    args = parser.parse_args(argv)

    port = _free_port(args.port) if args.free_port else args.port
    return Shell(
        root=args.root,
        port=port,
        debug=args.debug,
        smoke=args.smoke,
        token=args.token,
        drop_test=args.drop_test,
        ui_path=args.ui,
    ).run()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
