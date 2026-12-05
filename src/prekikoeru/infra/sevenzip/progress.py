from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

_PROGRESS = re.compile(r"^\s*(\d{1,3})%\s*(?:(\d+)\s*)?(?:([-+])\s*)?(.*)$")


@dataclass(frozen=True)
class ExtractProgress:
    percent: int
    current_file: Optional[str] = None
    message: Optional[str] = None
    raw: str = ""
    # 真实写盘速度（字节/秒），由 ProcessIoSampler 采样；无采样时为 0
    speed_bps: int = 0


class ProgressParser:
    """解析 7z -bsp1 的进度行。

    真实样例：
        0% 1 Open
        45% 3 + dir/file.wav
        100% 2 - other.wav
    """

    def __init__(self) -> None:
        self.last_percent = 0

    def feed(self, line: str) -> Optional[ExtractProgress]:
        raw = line.rstrip("\r\n")
        match = _PROGRESS.match(raw)
        if not match:
            return None
        percent = int(match.group(1))
        percent = max(0, min(100, percent))
        sign = match.group(3)
        tail = (match.group(4) or "").strip()
        current_file = tail if sign and tail else None
        message = tail if not current_file and tail else None
        # 7z 偶尔会回退百分比（solid/重试），保留最近的最大值给 UI 单调显示
        self.last_percent = max(self.last_percent, percent)
        return ExtractProgress(
            percent=percent,
            current_file=current_file,
            message=message,
            raw=raw,
        )
