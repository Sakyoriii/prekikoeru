# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 配置：onedir 桌面版（pywebview + 引擎 + 单文件界面）。

构建（在仓库根、装好依赖的环境里）：
    pyinstaller packaging/prekikoeru-web.spec --noconfirm

产物：dist/prekikoeru/prekikoeru.exe，界面在 dist/prekikoeru/ui/index.html。
"""

import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).resolve().parent
SRC = ROOT / "src"
# 前端可能在仓库外（本机工作区就是 web/ 与仓库同级），允许用 PK_UI 指定。
UI = Path(os.environ.get("PK_UI") or (ROOT / "web" / "dist" / "index.html"))
if not UI.is_file():
    raise SystemExit(f"找不到前端产物：{UI}；先跑 vite build，或用 PK_UI 指过去")
ICON = ROOT / "packaging" / "icon.ico"

hidden = [
    "uvicorn",
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "webview",
    "webview.platforms.winforms",
    "webview.platforms.edgechromium",
    "clr_loader",
    "pythonnet",
]
hidden += collect_submodules("uvicorn")
# 只收 windows 后端；webview.platforms 里还有 qt/gtk/cocoa/cef，
# 全收会把系统里的 PyQt5 一起拖进来（多 40MB）。
hidden += collect_submodules("webview.platforms.edgechromium")

a = Analysis(
    [str(SRC / "prekikoeru" / "ui_web" / "__main__.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=[
        (str(UI), "ui"),
        (str(ICON), "packaging"),
    ] if UI.is_file() and ICON.is_file() else [],
    hiddenimports=hidden,
    # 本地 hook 目录优先级高于 pyinstaller-hooks-contrib，用来盖掉给
    # pydantic v1 写的那份 hook（v2 上它会抛 AttributeError）。
    hookspath=[str(ROOT / "packaging" / "hooks")],
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "PyQt5",
        "PyQt6",
        "PySide2",
        "PySide6",
        "qtpy",
        "gi",
        "pytest",
        "IPython",
        "matplotlib",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="prekikoeru",
    console=False,
    disable_windowed_traceback=False,
    icon=str(ROOT / "packaging" / "icon.ico"),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    name="prekikoeru",
)
