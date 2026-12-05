from __future__ import annotations

import errno
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Iterable, Optional

_VOLUME = re.compile(r"\.(?:part)?\d{2,4}$|\.z\d{2}$", re.IGNORECASE)
_ARCHIVE_EXT = re.compile(r"\.(?:7z|zip|rar|tar|gz|bz2|xz|zst|001)$", re.IGNORECASE)
_RESERVED = re.compile(r'[<>:"/\\|?*]')

# 输出目录名占用表：unique_path 的「先查再改」在多 worker 下是 TOCTOU，
# claim_unique_path 在同一把锁里完成「查重 → 预留」，调用方拿到名字后再 os.replace。
# 预留只覆盖本进程；外部程序同时建同名目录的概率仍然存在，但已不再是主路径。
_claim_lock = threading.Lock()
_claims: set = set()


def _claim_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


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
    """返回一个当前不存在的候选名；不预留，仍有竞态，能用 claim_unique_path 就别用这个。"""
    path = Path(path)
    with _claim_lock:
        if not path.exists() and _claim_key(path) not in _claims:
            return path
        for index in range(2, max_tries + 2):
            candidate = path.with_name(f"{path.name} ({index})")
            if not candidate.exists() and _claim_key(candidate) not in _claims:
                return candidate
    raise FileExistsError(f"无法为 {path} 找到唯一名称")


def claim_unique_path(path: Path, *, max_tries: int = 1000) -> Path:
    """原子地占用一个不存在的候选名；成功后必须 release_claim。

    与 unique_path 的区别：名字在锁内被记进 _claims，另一个线程不会同时选中它。
    """
    path = Path(path)
    with _claim_lock:
        candidates = [path]
        candidates.extend(path.with_name(f"{path.name} ({index})") for index in range(2, max_tries + 2))
        for candidate in candidates:
            key = _claim_key(candidate)
            if not candidate.exists() and key not in _claims:
                _claims.add(key)
                return candidate
    raise FileExistsError(f"无法为 {path} 找到唯一名称")


def release_claim(path: Path) -> None:
    """释放 claim_unique_path 的预留；无论成功失败都应在 finally 里调用。"""
    with _claim_lock:
        _claims.discard(_claim_key(Path(path)))


def claim_and_replace(source: Path, target: Path) -> Path:
    """原子改名：先占用唯一目标名，再 os.replace。

    Windows 上 `os.replace` 偶尔会被杀软/资源管理器/7z 残留句柄短暂占用
    （WinError 5/32、EACCES/EPERM）。这里退避重试；每次重试重新 claim，
    目标若被外部创建就自动改用 `(2)` 之类的名字。
    """
    return _claim_and_apply(source, target, move=False)


def claim_and_move(source: Path, target: Path) -> Path:
    """原子移动（可跨卷）：先占用唯一目标名，再 shutil.move；同样带锁重试。"""
    return _claim_and_apply(source, target, move=True)


_RETRY_DELAYS = (0.1, 0.2, 0.4, 0.8)


def _is_transient_lock(err: OSError) -> bool:
    if getattr(err, "winerror", None) in (5, 32):
        return True
    return err.errno in (errno.EACCES, errno.EPERM, errno.EBUSY)


def _claim_and_apply(source: Path, target: Path, *, move: bool) -> Path:
    last_error: Optional[OSError] = None
    for delay in (0.0, *_RETRY_DELAYS):
        if delay:
            time.sleep(delay)
        claimed = claim_unique_path(target)
        try:
            if move:
                shutil.move(str(source), str(claimed))
            else:
                os.replace(source, claimed)
        except OSError as err:
            release_claim(claimed)
            last_error = err
            if not _is_transient_lock(err):
                raise
            continue
        release_claim(claimed)
        return claimed
    assert last_error is not None
    raise last_error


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
