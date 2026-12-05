from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

APP_DIR_NAME = "prekikoeru"


@dataclass(frozen=True)
class AppPaths:
    root: Path
    config: Path
    state: Path
    cache: Path
    passwords: Path
    logs: Path
    tmp: Path

    def ensure(self) -> "AppPaths":
        for directory in (self.root, self.logs, self.tmp):
            directory.mkdir(parents=True, exist_ok=True)
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.cache.parent.mkdir(parents=True, exist_ok=True)
        self.passwords.parent.mkdir(parents=True, exist_ok=True)
        return self


def default_root(*, portable: bool = False) -> Path:
    if portable:
        base = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path.cwd()
        return base / "data"
    env_root = os.environ.get("PREKIKOERU_DATA")
    if env_root:
        return Path(env_root)
    if getattr(sys, "frozen", False):
        # 打包版默认便携：数据放 exe 同目录 data/，不往系统盘写。
        return Path(sys.executable).resolve().parent / "data"
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA")
        if not base:
            base = str(Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = str(Path.home() / "Library" / "Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / APP_DIR_NAME


def app_paths(root: Optional[Path] = None, *, portable: bool = False) -> AppPaths:
    root = Path(root) if root is not None else default_root(portable=portable)
    return AppPaths(
        root=root,
        config=root / "config.yaml",
        state=root / "state.db",
        cache=root / "cache.db",
        passwords=root / "passwords.json",
        logs=root / "logs",
        tmp=root / "tmp",
    )
