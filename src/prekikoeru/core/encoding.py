"""修复 ZIP/7z 在非日文系统上把 Shift-JIS 文件名按 GBK 解码产生的乱码。

典型现象：`おまけ.txt` 变成 `偍傑偗.txt`。这类乱码是“Shift-JIS 字节被当成
GBK 解码”，所以可以反向编码回 GBK 字节、再按 CP932 解回来。
只处理带 Shift-JIS→GBK 特征字的文件名，避免误改正常中文。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import List, Optional, Tuple

from prekikoeru.core.paths import claim_and_move

# 所有合法 Shift-JIS 双字节序列按 GBK 解码出来的字符。
# 这些字在正常中文/日文文件名里很少成片出现，用来做保守判断。
def _build_markers() -> frozenset:
    markers = set()
    for lead in list(range(0x81, 0xA0)) + list(range(0xE0, 0xF0)):
        for trail in list(range(0x40, 0x7F)) + list(range(0x80, 0xFD)):
            raw = bytes([lead, trail])
            try:
                markers.add(raw.decode("gbk"))
            except UnicodeDecodeError:
                continue
    return frozenset(markers)


_GBK_SJIS_MARKERS = _build_markers()


def recover_mojibake_name(name: str) -> Optional[str]:
    """如果能确定是 Shift-JIS→GBK 乱码，返回还原后的名字；否则 None。"""
    if not name:
        return None
    non_ascii = [char for char in name if ord(char) > 127]
    if not non_ascii:
        return None
    marker_count = sum(1 for char in non_ascii if char in _GBK_SJIS_MARKERS)
    # 至少 80% 的非 ASCII 字符都是 SJIS→GBK 的特征字，才认为是整段乱码。
    if marker_count == 0 or marker_count / len(non_ascii) < 0.8:
        return None
    try:
        raw = name.encode("gbk")
    except UnicodeEncodeError:
        return None
    try:
        fixed = raw.decode("cp932")
    except UnicodeDecodeError:
        return None
    if not fixed or fixed == name:
        return None
    # 特征字已经足够强（正常文件名几乎不会同时出现多个 0x82xx 的 GBK 字符），
    # 不再强制还原结果含假名——`杮曇壒惡` 还原后是 `本編音声`（纯汉字）。
    return fixed


def repair_mojibake_tree(root: Path, *, dry_run: bool = False) -> List[Tuple[Path, Path]]:
    """自底向上修复目录树里能确定是 GBK 误码的文件/目录名。

    返回 [(原路径, 新路径)]；dry_run 只计算不落盘。
    """
    root = Path(root)
    if not root.is_dir():
        return []
    changed: List[Tuple[Path, Path]] = []
    for current, dirnames, filenames in os.walk(root, topdown=False):
        current_path = Path(current)
        for name in list(filenames) + list(dirnames):
            if name in (".", ".."):
                continue
            old = current_path / name
            if old.is_symlink():
                continue
            fixed = recover_mojibake_name(name)
            if fixed is None:
                continue
            target = old.with_name(fixed)
            if dry_run:
                changed.append((old, target))
                continue
            try:
                moved = claim_and_move(old, target)
            except OSError:
                continue
            changed.append((old, moved))
    return changed
