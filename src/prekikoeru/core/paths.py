from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Iterable, Optional

_VOLUME = re.compile(r"\.(?:part)?\d{2,4}$|\.z\d{2}$", re.IGNORECASE)
_ARCHIVE_EXT = re.compile(r"\.(?:7z|zip|rar|tar|gz|bz2|xz|zst|001)$", re.IGNORECASE)
_RESERVED = re.compile(r'[<>:"/\\|?*]')


def writable_error(path: Path) -> Optional[str]:
    """检查目录（或其最近存在的父目录）是否可写；不创建目标目录。"""
    path = Path(path)
    target = path
    while not target.exists() and target != target.parent:
        target = target.parent
    if not target.exists():
        return f"父目录不存在：{path}"
    probe = target / ".prekikoeru-write-test"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as err:
        return f"{type(err).__name__}: {err}"
    return None


def sanitize_filename(name: str) -> str:
    name = _RESERVED.sub("_", name).strip().rstrip(".")
    if not name:
        name = "archive"
    # Windows 保留名
    if name.upper().split(".")[0] in {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }:
        name = "_" + name
    return name[:180]


def archive_output_name(archive_name: str) -> str:
    """从压缩包名生成输出目录名：去分卷后缀、去一层压缩扩展名。"""
    base = Path(archive_name).name
    base = _VOLUME.sub("", base)
    base = _ARCHIVE_EXT.sub("", base)
    base = _VOLUME.sub("", base)
    return sanitize_filename(base)


def unique_path(path: Path, *, max_tries: int = 1000) -> Path:
    if not path.exists():
        return path
    for index in range(2, max_tries + 2):
        candidate = path.with_name(f"{path.name} ({index})")
        if not candidate.exists():
            return candidate
    raise FileExistsError(f"无法为 {path} 找到唯一名称")


def ensure_empty_dir(path: Path) -> Path:
    if path.exists():
        import shutil

        shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=True)
    return path


def total_size(entries: Iterable) -> int:
    return sum(getattr(entry, "size", 0) for entry in entries)


def volume_root(path: Path) -> str:
    """路径所在卷的标识。

    Windows 走 `GetVolumePathNameW`（挂载点也能识别），其它平台退回 `st_dev`；
    路径还不存在时向上找最近的已存在目录再判断。
    """
    probe = Path(path)
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    if os.name == "nt":
        try:
            import ctypes

            buffer = ctypes.create_unicode_buffer(32768)
            if ctypes.windll.kernel32.GetVolumePathNameW(str(probe), buffer, len(buffer)):
                return buffer.value.rstrip("\\").casefold()
        except (AttributeError, OSError):  # pragma: no cover - 仅非 Windows 会走到
            pass
    try:
        return f"dev:{os.stat(probe).st_dev}"
    except OSError:
        return os.path.splitdrive(str(probe))[0].casefold()


def same_volume(left: Path, right: Path) -> bool:
    """两个路径是否在同一卷上。

    同卷时 `shutil.move` 只是 rename（几乎零 I/O）；跨卷会退化成读一遍、写一遍。
    """
    return volume_root(left) == volume_root(right)
