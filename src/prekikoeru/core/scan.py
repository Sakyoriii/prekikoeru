from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from prekikoeru.core.passwords import extract_rj
from prekikoeru.core.volumes import analyze_volume_set, detect_renamed_volume_set

_ARCHIVE_SUFFIXES = {
    ".7z", ".zip", ".rar", ".tar", ".gz", ".bz2", ".xz", ".zst",
    ".tgz", ".tbz2", ".txz", ".lzh", ".arj", ".cab", ".iso",
}
_VOLUME = re.compile(
    r"\.(?:7z|zip|rar)\.\d{2,4}$|\.z\d{2}$|\.r\d{2,3}$|\.part\d+(?:\.rar)?$",
    re.IGNORECASE,
)
# 纯数字后缀（0721.810 / 0721.1919）：只有文件头能证明是压缩包时才算候选，
# 否则要把“改名分卷”当成普通文件交给 7z 探测，而不是直接生成子任务。
_NUMERIC_SUFFIX = re.compile(r"\.\d{2,6}$")
_OBFUSCATED_MAIN = re.compile(r"^(?P<base>.+?)\.7[^\d]z$")
_OBFUSCATED_PART = re.compile(r"^(?P<base>.+?)\.7(?P<num>\d{2,3})$")
_7Z_MAGIC = b"7z\xbc\xaf\x27\x1c"
_ZIP_MAGIC = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
_RAR_MAGIC = (b"Rar!\x1a\x07",)


def _has_archive_magic(path: Path) -> bool:
    try:
        with open(path, "rb") as file:
            head = file.read(8)
    except OSError:
        return False
    return (
        head.startswith(_7Z_MAGIC)
        or head.startswith(_ZIP_MAGIC)
        or head.startswith(_RAR_MAGIC)
    )


def is_confident_archive(path: Path) -> bool:
    """已知后缀/分卷命名/文件头能确定的压缩包（无需额外探测）。"""
    path = Path(path)
    name = path.name
    if path.suffix.lower() in _ARCHIVE_SUFFIXES:
        return True
    if _VOLUME.search(name) or _OBFUSCATED_MAIN.match(name) or _OBFUSCATED_PART.match(name):
        return True
    if _NUMERIC_SUFFIX.search(name):
        return _has_archive_magic(path)
    return _has_archive_magic(path)


def is_archive_candidate(
    path: Path,
    *,
    blacklist: Iterable[str] = (),
    sniff: bool = True,
    allow_unknown: bool = True,
    extra_suffixes: Iterable[str] = (),
) -> bool:
    path = Path(path)
    name = path.name
    if name.lower() in {"desktop.ini", "thumbs.db"}:
        return False
    suffix = path.suffix.lower()
    blocked = {str(item).lower().lstrip(".") for item in blacklist}
    if suffix.lstrip(".") in blocked:
        return False
    extra = {str(item).lower().lstrip(".") for item in extra_suffixes}
    if suffix.lstrip(".") in extra:
        return True
    if suffix in _ARCHIVE_SUFFIXES:
        return True
    if _VOLUME.search(name):
        return True
    if _NUMERIC_SUFFIX.search(name):
        return sniff and _has_archive_magic(path)
    if sniff and _has_archive_magic(path):
        return True
    # 扫描解压结果时允许未知/伪装文件作为候选（由 7z list 探测）；
    # CLI 展开输入目录时只接受能确定的压缩包。
    return allow_unknown


def _obfuscated_groups(files: Sequence[Path]) -> Dict[Path, Tuple[Path, ...]]:
    """识别 ``1919.7删z + 1919.701/702`` 这类改名分卷，返回 {入口: 全部成员}。"""
    mains: Dict[str, Path] = {}
    parts: Dict[str, List[Path]] = {}
    for path in files:
        match = _OBFUSCATED_MAIN.match(path.name)
        if match:
            mains[match.group("base")] = path
            continue
        match = _OBFUSCATED_PART.match(path.name)
        if match:
            parts.setdefault(match.group("base"), []).append(path)
    groups: Dict[Path, Tuple[Path, ...]] = {}
    for base, main in mains.items():
        siblings = sorted(parts.get(base, []), key=lambda p: p.name.lower())
        if not siblings:
            continue
        groups[main] = (main, *siblings)
    return groups


def archive_members(path: Path) -> List[Path]:
    """返回一个包所属的全部分卷文件（用于 after_inner 清理与体积统计）。"""
    path = Path(path)
    try:
        files = [item for item in path.parent.iterdir() if item.is_file()]
    except OSError:
        return [path]
    for members in _obfuscated_groups(files).values():
        if path in members:
            return list(members)
    renamed = detect_renamed_volume_set(files, path)
    if renamed is not None and path in renamed.members:
        return list(renamed.members)
    volume = analyze_volume_set(files, path)
    if volume is not None:
        return list(volume.paths)
    return [path]


def archive_disk_size(path: Path) -> int:
    """计算压缩包（含全部分卷）在磁盘上的实际总字节数；文件不存在时返回 0。"""
    total = 0
    for member in archive_members(path):
        try:
            if member.is_file():
                total += int(member.stat().st_size)
        except OSError:
            continue
    return total


def find_nested_archives(
    root: Path,
    *,
    skip: Optional[Iterable[Path]] = None,
    blacklist: Iterable[str] = (),
) -> List[Path]:
    """在解压结果里找可能是压缩包的文件；真正是否可解由 child task 探测。"""
    root = Path(root)
    if not root.exists():
        return []
    skip_set = {Path(p).resolve() for p in (skip or ())}
    found: List[Path] = []
    for current, dirs, names in os.walk(root):
        # 改名分卷物化用的同卷临时目录，不要被当成内层包再扫一遍
        dirs[:] = [name for name in dirs if not name.startswith(".pkvol-")]
        directory = Path(current)
        files = []
        for name in names:
            path = directory / name
            if path.resolve() in skip_set:
                continue
            files.append(path)
        consumed = set()
        for entry, members in _obfuscated_groups(files).items():
            found.append(entry)
            consumed.update(member.resolve() for member in members)

        for path in files:
            if path in consumed or path.resolve() in consumed:
                continue
            if not is_archive_candidate(path, blacklist=blacklist):
                continue
            renamed = detect_renamed_volume_set(files, path)
            if renamed is not None:
                if path.resolve() != renamed.entry.resolve():
                    continue
            else:
                volume = analyze_volume_set(files, path)
                if volume is not None:
                    if path.resolve() != volume.entry_point.resolve():
                        continue
            found.append(path)
    return sorted(set(found))



def find_archive_children(
    root: Path,
    parent_source: Path,
    *,
    skip: Sequence[Path] = (),
    blacklist: Iterable[str] = (),
) -> List[Path]:
    """只返回解压结果中的内层包，排除父任务自身源文件（若在输出树内）。"""
    children = find_nested_archives(root, skip=[parent_source, *skip], blacklist=blacklist)
    parent_resolved = Path(parent_source).resolve()
    return [path for path in children if path.resolve() != parent_resolved]


@dataclass(frozen=True)
class WorkFolder:
    rjcode: str
    path: Path


def find_work_folders(root: Path, *, max_depth: int = 2) -> List[WorkFolder]:
    """深度优先找含 RJ 号的作品文件夹；命中即停，不再向下钻。

    语义对齐旧 Scaner：root 自身也算（深度 0），max_depth=0 只检查 root。
    不跟随符号链接/目录联接，避免环。
    """
    root = Path(root)
    if not root.is_dir():
        return []
    depth_limit = max(0, int(max_depth))
    found: List[WorkFolder] = []
    visited = set()

    def walk(folder: Path, depth: int) -> None:
        try:
            resolved = folder.resolve()
        except OSError:
            return
        if resolved in visited:
            return
        visited.add(resolved)

        rjcode = extract_rj(folder.name)
        if rjcode:
            found.append(WorkFolder(rjcode=rjcode, path=folder))
            return
        if depth >= depth_limit:
            return
        try:
            entries = sorted(
                (entry for entry in os.scandir(folder) if entry.is_dir(follow_symlinks=False)),
                key=lambda entry: entry.name.lower(),
            )
        except OSError:
            return
        for entry in entries:
            walk(Path(entry.path), depth + 1)

    walk(root, 0)
    return found


def volume_entry_point(path: Path) -> Path:
    """分卷成员一律折回入口卷；普通文件原样返回。"""
    path = Path(path)
    if not path.is_file():
        return path
    try:
        siblings = [item for item in path.parent.iterdir() if item.is_file()]
        renamed = detect_renamed_volume_set(siblings, path)
        if renamed is not None:
            return renamed.entry
        volume = analyze_volume_set(siblings, path)
    except OSError:
        return path
    return volume.entry_point if volume is not None else path


def resolve_entry_points(paths: Iterable[str]) -> List[Path]:
    """把一批输入路径整理成「该入队的入口」。

    分卷必须整体看：把 x.7z.001/002/003 一起拖进来，只应该产生一个任务，
    并且落在入口卷上（7z 自己会顺着卷读完）。目录原样保留。
    """
    ordered: List[Path] = []
    seen: set = set()
    for raw in paths:
        text = (raw or "").strip()
        if not text:
            continue
        entry = volume_entry_point(Path(text))
        if entry in seen:
            continue
        seen.add(entry)
        ordered.append(entry)
    return ordered


_VOLNUM = r"(?:0*[2-9]|0*[1-9]\d+)"
_CONTINUATION = re.compile(
    rf"(?:\.part{_VOLNUM}\.rar$)"
    rf"|(?:\.(?:7z|zip|rar)\.{_VOLNUM}$)"
    r"|(?:\.r\d{2,3}$)"
    r"|(?:\.z0*[1-9]\d*$)",
    re.IGNORECASE,
)


def is_volume_continuation(path: Path) -> bool:
    """目录展开时跳过后续分卷，只提交首卷。"""
    return bool(_CONTINUATION.search(Path(path).name))


def expand_inputs(
    inputs: Iterable[str],
    *,
    extra_suffixes: Iterable[str] = (),
) -> List[Path]:
    """把用户给的路径展开成「待提交的压缩包」列表。

    目录按 is_archive_candidate 过滤、跳过后续分卷；文件原样保留（分卷入口的
    归并交给 TaskManager.submit 按源文件做，调用方不需要关心）。
    extra_suffixes 用于把 mp4/mkv 隐写包纳入目录扫描（由 stego 设置提供）。
    """
    result: List[Path] = []
    seen = set()

    def add(path: Path) -> None:
        try:
            key = path.resolve()
        except OSError:
            key = path.absolute()
        if key in seen:
            return
        seen.add(key)
        result.append(path)

    for raw in inputs:
        path = Path(raw)
        if path.is_file():
            add(path)
            continue
        if path.is_dir():
            for current, _dirs, files in os.walk(path):
                for name in sorted(files):
                    candidate = Path(current) / name
                    if not is_archive_candidate(
                        candidate,
                        allow_unknown=False,
                        extra_suffixes=extra_suffixes,
                    ):
                        continue
                    if is_volume_continuation(candidate):
                        continue
                    add(candidate)
            continue
        raise FileNotFoundError(f"输入不存在：{raw}")
    return result
