# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir spec: python -m PyInstaller packaging/prekikoeru.spec"""

from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent
SRC = ROOT / "src"
SEVENZIP = ROOT / "tools" / "7z"
ICON = ROOT / "packaging" / "icon.ico"

datas = []
if SEVENZIP.is_dir():
    datas.append((str(SEVENZIP), "tools/7z"))
if ICON.is_file():
    datas.append((str(ICON), "packaging"))

a = Analysis(
    [str(SRC / "prekikoeru" / "ui" / "app.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=datas,
    hiddenimports=["prekikoeru.ui.app"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="prekikoeru",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(ICON) if ICON.is_file() else None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="prekikoeru",
)
