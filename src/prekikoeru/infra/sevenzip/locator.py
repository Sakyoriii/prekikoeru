from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

_VERSION_PATTERN = re.compile(r"7-Zip\s+(\d+\.\d+)", re.IGNORECASE)


@dataclass(frozen=True)
class SevenZipInstall:
    path: Path
    version: Optional[str] = None
    source: str = "unknown"


def _creation_flags() -> int:
    # Windows: 不弹控制台窗口；其它平台为 0
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def parse_version(text: str) -> Optional[str]:
    match = _VERSION_PATTERN.search(text)
    return match.group(1) if match else None


def get_version(exe: Path, timeout: float = 10.0) -> Optional[str]:
    """运行 `7z i`，解析版本号；失败返回 None。"""
    try:
        result = subprocess.run(
            [str(exe), "i"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=_creation_flags(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = (result.stdout or b"") + b"\n" + (result.stderr or b"")
    return parse_version(text.decode("utf-8", errors="replace"))


def _registry_candidates() -> List[Path]:
    candidates: List[Path] = []
    try:
        import winreg  # type: ignore
    except ImportError:
        return candidates

    keys = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\7-Zip"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\7-Zip"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\7-Zip"),
    ]
    for root, key_path in keys:
        try:
            with winreg.OpenKey(root, key_path) as key:
                for value_name in ("Path64", "Path"):
                    try:
                        value, _ = winreg.QueryValueEx(key, value_name)
                    except OSError:
                        continue
                    if value:
                        candidates.append(Path(value) / "7z.exe")
        except OSError:
            continue
    return candidates


def _program_files_candidates() -> List[Path]:
    candidates: List[Path] = []
    for env_name in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        base = os.environ.get(env_name)
        if base:
            candidates.append(Path(base) / "7-Zip" / "7z.exe")
    return candidates


def _explicit_candidate(value: object) -> List[Path]:
    if not value:
        return []
    path = Path(str(value)).expanduser()
    if path.is_dir():
        return [path / "7z.exe", path / "7za.exe"]
    return [path]


def _bundled_candidates() -> List[Path]:
    roots: List[Path] = []
    if getattr(sys, "frozen", False):
        roots.append(Path(sys.executable).resolve().parent)
    roots.append(Path.cwd())
    try:
        roots.append(Path(__file__).resolve().parents[4])
    except IndexError:
        pass
    candidates: List[Path] = []
    for root in roots:
        candidates.extend(
            [
                root / "tools" / "7z" / "7z.exe",
                root / "7z" / "7z.exe",
                root / "7z.exe",
            ]
        )
    return candidates


def find_7z(explicit: Optional[object] = None) -> Optional[SevenZipInstall]:
    """按“显式配置 → PATH → 程序目录 tools/7z → 注册表 → Program Files”查找。"""
    candidates: List[Path] = []
    candidates.extend(_explicit_candidate(explicit))
    env_path = os.environ.get("SEVENZIP_PATH")
    if env_path:
        candidates.extend(_explicit_candidate(env_path))

    for name in ("7z", "7za", "7zr"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))

    candidates.extend(_bundled_candidates())
    candidates.extend(_registry_candidates())
    candidates.extend(_program_files_candidates())

    seen = set()
    for path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if not resolved.is_file():
            continue
        version = get_version(resolved)
        return SevenZipInstall(path=resolved, version=version, source="auto")
    return None
