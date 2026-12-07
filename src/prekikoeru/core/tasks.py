from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional

from prekikoeru.core.models import ArchiveInfo


class TaskStatus(str, Enum):
    QUEUED = "queued"
    PROBING = "probing"
    EXTRACTING = "extracting"
    NEEDS_PASSWORD = "needs_password"
    UNNESTING = "unnesting"
    SCANNING = "scanning"
    INSERT_RJ = "insert_rj"
    FILTERING = "filtering"
    RENAMING = "renaming"
    NEEDS_ATTENTION = "needs_attention"
    INTERRUPTED = "interrupted"
    DONE = "done"
    SKIPPED = "skipped"
    FAILED = "failed"
    CANCELLED = "cancelled"

    def is_terminal(self) -> bool:
        """已经跑完（不可能再自己往前走）的状态。"""
        return self in _TERMINAL_STATUSES


_TERMINAL_STATUSES = frozenset(
    {
        TaskStatus.DONE,
        TaskStatus.SKIPPED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    }
)


class Stage(str, Enum):
    PROBE = "probe"
    EXTRACT = "extract"
    UNNEST = "unnest"
    SCAN = "scan"
    INSERT_RJ = "insert_rj"
    FILTER = "filter"
    RENAME = "rename"


@dataclass
class TaskError:
    code: str
    message: str
    stage: Optional[Stage] = None
    detail: Optional[str] = None


@dataclass
class Task:
    source: Path
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    parent_id: Optional[str] = None
    name: str = ""
    status: TaskStatus = TaskStatus.QUEUED
    stage: Optional[Stage] = None
    output_root: Optional[Path] = None
    merge_into: Optional[Path] = None
    password: Optional[str] = None
    attempts: int = 0
    # 用户手动补的 RJ：改名时优先用它（添加后就能补，不必等改名失败）
    rj_override: Optional[str] = None
    # 包内匹配到多个 RJ 时的候选，供补号对话框直接选
    rj_candidates: List[str] = field(default_factory=list)
    progress: float = 0.0
    current_file: Optional[str] = None
    # 解压阶段 7z 子进程的真实写盘速度（字节/秒），0 表示未采样到
    speed_bps: int = 0
    # 源压缩包（含分卷）在磁盘上的字节数；任务未探测前供界面显示真实大小
    source_size: int = 0
    archive: Optional[ArchiveInfo] = None
    error: Optional[TaskError] = None
    operations: List[Dict] = field(default_factory=list)
    created_at: datetime = field(default_factory=datetime.now)
    updated_at: datetime = field(default_factory=datetime.now)
    # 真正开始处理 / 处理完的时间；排队和等密码的时间都不计入「用时」
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None

    def __post_init__(self) -> None:
        self.source = Path(self.source)
        if not self.name:
            self.name = self.source.name

    @property
    def speed_mbps(self) -> float:
        return self.speed_bps / (1024 * 1024)

    @property
    def elapsed_ms(self) -> int:
        """本次处理的耗时；还在跑就按当前时间算。"""
        if self.started_at is None:
            return 0
        end = self.finished_at or datetime.now()
        return max(0, int((end - self.started_at).total_seconds() * 1000))

    def touch(self) -> None:
        self.updated_at = datetime.now()
