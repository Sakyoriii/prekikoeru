from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional


@dataclass(frozen=True)
class ArchiveEntry:
    """压缩包内一个条目（文件或目录）。

    path 统一使用 '/' 分隔，便于跨平台和 UI 展示。
    """

    path: str
    size: int = 0
    packed_size: Optional[int] = None
    is_dir: bool = False
    encrypted: bool = False
    crc: Optional[str] = None
    modified: Optional[str] = None
    method: Optional[str] = None

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]


@dataclass
class ArchiveInfo:
    """7z l -slt 的结构化结果。"""

    path: Optional[Path] = None
    format: Optional[str] = None
    is_split: bool = False
    volume_count: Optional[int] = None
    total_size: int = 0
    solid: bool = False
    # 档案级字段（7z -slt）：Method=Copy / LZMA2:…，Blocks=数据块数
    method: Optional[str] = None
    blocks: Optional[int] = None
    header_encrypted: bool = False
    codepage: Optional[int] = None
    entries: List[ArchiveEntry] = field(default_factory=list)

    @property
    def encrypted(self) -> bool:
        """是否有条目加密（不含 header 加密；header 加密时通常无法列目录）。"""
        return self.header_encrypted or any(e.encrypted for e in self.entries)

    @property
    def files(self) -> List[ArchiveEntry]:
        return [e for e in self.entries if not e.is_dir]

    @property
    def dirs(self) -> List[ArchiveEntry]:
        return [e for e in self.entries if e.is_dir]

    def smallest_encrypted_file(self) -> Optional[ArchiveEntry]:
        """用于“测试即执行”的候选文件：最小的加密非目录条目。"""
        candidates = [e for e in self.entries if not e.is_dir and e.encrypted]
        if not candidates:
            return None
        return min(candidates, key=lambda e: e.size)
