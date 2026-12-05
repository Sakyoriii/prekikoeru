from __future__ import annotations

import re
from pathlib import Path
from typing import List, Optional

from prekikoeru.core.models import ArchiveEntry, ArchiveInfo


class SltParseError(ValueError):
    """无法把 7z -slt 输出解析成 ArchiveInfo。"""


_DASH_BLOCK = re.compile(r"^-{2,}\s*$")
_ENTRY_MARKERS = ("Attributes", "CRC", "Encrypted", "Modified", "Method", "Block", "Offset", "Unpack Size")


def _to_int(value: Optional[str]) -> Optional[int]:
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _normalize_path(value: str) -> str:
    value = value.strip().replace("\\", "/")
    while value.startswith("./"):
        value = value[2:]
    return value


def _split_blocks(text: str) -> List[dict]:
    """按 7z -slt 的 -- / ---- / ---------- 分隔符切块。

    7z 的 -slt 输出是若干 key = value 块；块之间用 2 个以上短横线分隔。
    分卷归档会先出现 Type=Split 的包装块，再出现内层归档块，最后才是文件块。
    """

    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: List[dict] = []
    current: dict = {}

    def flush() -> None:
        nonlocal current
        if current:
            blocks.append(current)
            current = {}

    for line in lines:
        if _DASH_BLOCK.match(line):
            flush()
            continue
        # 7z 的 -slt 用空行分隔条目；只在短横线处切块会把多条目并成一块（Path 被覆盖，
        # 最后只剩最后一个文件）。空行和重复的 Path 都视为条目边界。
        if not line.strip():
            flush()
            continue
        if " = " not in line:
            continue
        key, _, value = line.partition(" = ")
        key = key.strip()
        if not key:
            continue
        if key == "Path" and "Path" in current:
            flush()
        current[key] = value.rstrip()

    flush()
    return blocks


def _is_entry_block(block: dict) -> bool:
    if "Path" not in block:
        return False
    # 归档描述块（Type=7z/zip/Split）不是文件；但 -t# 的视频流条目会带
    # Type=zip/空 和 Offset/Unpack Size，需要按流条目收下。
    if "Type" in block:
        if "Offset" in block or "Unpack Size" in block:
            return True
        return False
    if block.get("Folder") == "+":
        return True
    return any(marker in block for marker in _ENTRY_MARKERS)


def parse_slt(text: str, archive_path: Optional[Path] = None) -> ArchiveInfo:
    """解析 `7z l -slt -sccUTF-8` 的 stdout。"""

    blocks = _split_blocks(text)
    if not blocks:
        raise SltParseError("no key/value blocks found")

    info = ArchiveInfo(path=archive_path)

    outer_type: Optional[str] = None
    inner_type: Optional[str] = None
    solid = False
    volumes: Optional[int] = None
    archive_method: Optional[str] = None
    archive_blocks: Optional[int] = None

    for block in blocks:
        block_type = block.get("Type")
        if block_type:
            block_type_lower = block_type.lower()
            if block_type_lower == "split":
                outer_type = block_type
                info.is_split = True
            elif outer_type == "Split" and inner_type is None:
                # 分卷的内层归档块（Path = xxx.7z, Type = 7z）
                inner_type = block_type
            elif outer_type is None:
                outer_type = block_type
                if not info.format:
                    info.format = block_type
            if block.get("Solid") == "+":
                solid = True

        if "Volumes" in block:
            value = _to_int(block.get("Volumes"))
            if value:
                volumes = value

        if not _is_entry_block(block):
            # 档案描述块：Method / Blocks 用来判断这个包是 MT 还是 ST/IO。
            # 分卷会先有 Split 包装块、再出现内层归档块，后出现的值优先。
            if block.get("Method"):
                archive_method = block["Method"]
            if "Blocks" in block:
                archive_blocks = _to_int(block.get("Blocks"))
            continue

        path = _normalize_path(block.get("Path", ""))
        if not path:
            continue
        is_dir = block.get("Folder") == "+" or block.get("Attributes", "").startswith("D")
        entry = ArchiveEntry(
            path=path,
            size=_to_int(block.get("Size")) or 0,
            packed_size=_to_int(block.get("Packed Size")),
            is_dir=is_dir,
            encrypted=block.get("Encrypted") == "+",
            crc=block.get("CRC") or None,
            modified=block.get("Modified") or None,
            method=block.get("Method") or None,
        )
        info.entries.append(entry)

    if info.path is None:
        header_path = next((b.get("Path") for b in blocks if b.get("Path")), None)
        if header_path:
            info.path = Path(header_path)

    if outer_type == "Split":
        info.format = inner_type or outer_type
    elif info.format is None:
        info.format = outer_type

    info.volume_count = volumes
    info.solid = solid
    info.method = archive_method
    info.blocks = archive_blocks
    info.total_size = sum(e.size for e in info.entries)

    # 同一路径只保留一次（7z 某些格式可能重复列出）
    deduped: List[ArchiveEntry] = []
    seen = set()
    for entry in info.entries:
        if entry.path in seen:
            continue
        seen.add(entry.path)
        deduped.append(entry)
    info.entries = deduped

    return info


def parse_slt_file(path: Path) -> ArchiveInfo:
    return parse_slt(Path(path).read_text(encoding="utf-8-sig"), archive_path=Path(path))
