from __future__ import annotations

import os
import re
import shutil
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence

from prekikoeru.core.config import FilterRule
from prekikoeru.core.models import ArchiveEntry
from prekikoeru.core.paths import claim_and_move, claim_and_replace

_SYSTEM_FILES = {"desktop.ini", "thumbs.db"}

# 同一 merge_into 根下的子包会并发合并：加锁 + 原子占用目标名，避免目录套目录。
_MERGE_LOCKS_GUARD = threading.Lock()
_MERGE_LOCKS: Dict[str, threading.RLock] = {}


def _merge_lock_for(target: Path) -> threading.RLock:
    try:
        key = str(target.resolve()).casefold()
    except OSError:
        key = os.path.abspath(str(target)).casefold()
    with _MERGE_LOCKS_GUARD:
        return _MERGE_LOCKS.setdefault(key, threading.RLock())


class PostProcessError(Exception):
    pass


def unnest(root: Path, *, max_depth: int = 20) -> Path:
    """把单链套娃目录的内容逐层搬到 root，返回最终根目录。"""
    root = Path(root)
    current = root
    for _ in range(max_depth):
        entries = [p for p in current.iterdir()]
        dirs = [p for p in entries if p.is_dir()]
        files = [
            p for p in entries
            if p.is_file() and p.name.lower() not in _SYSTEM_FILES
        ]
        if len(dirs) != 1 or files:
            return current
        child = dirs[0]
        for item in list(child.iterdir()):
            claim_and_move(item, current / item.name)
        child.rmdir()
    raise PostProcessError("套娃目录超过最大深度")


def insert_rj(root: Path, rjcode: Optional[str]) -> Path:
    """文件夹名不含 RJ 时追加 -RJxxxx；已含则原样返回。"""
    root = Path(root)
    rjcode = (rjcode or "").strip().upper()
    if not rjcode or rjcode in root.name.upper():
        return root
    return claim_and_replace(root, root.with_name(f"{root.name}-{rjcode}"))


def rename_folder(root: Path, new_name: str) -> Path:
    root = Path(root)
    new_name = (new_name or "").strip()
    if not new_name or new_name == root.name:
        return root
    return claim_and_replace(root, root.with_name(new_name))


def merge_tree(source: Path, target: Path) -> Dict[Path, Path]:
    """把 source 顶层内容并入 target，返回 {原路径: 新路径}；不覆盖同名。"""
    source = Path(source)
    target = Path(target)
    moved: Dict[Path, Path] = {}
    with _merge_lock_for(target):
        target.mkdir(parents=True, exist_ok=True)
        for item in list(source.iterdir()):
            moved[item] = claim_and_move(item, target / item.name)
    try:
        source.rmdir()
    except OSError:
        pass
    return moved


class TemplateError(ValueError):
    pass


def format_name(
    template: str,
    metadata: Dict,
    *,
    delimiter: str = " ",
    cv_left: str = "",
    cv_right: str = "",
) -> str:
    """按配置模板生成名字；只允许已知变量。"""
    values = dict(metadata)
    cvs = values.get("cvs") or []
    tags = values.get("tags") or []
    values.setdefault("cv_list", cv_left + delimiter.join(str(x) for x in cvs) + cv_right if cvs else "")
    values.setdefault("tags", delimiter.join(str(x) for x in tags))
    try:
        return template.format_map(values).strip()
    except KeyError as err:
        raise TemplateError(f"模板变量不存在：{err}") from err
    except ValueError as err:
        raise TemplateError(f"模板格式错误：{err}") from err


@dataclass(frozen=True)
class FilterHit:
    path: Path
    rule: str
    moved_to: Optional[Path] = None


def _delete(
    path: Path,
    root: Path,
    recycle_root: Optional[Path],
    logical: bool,
) -> Optional[Path]:
    resolved = path.resolve()
    if root.resolve() not in resolved.parents and resolved != root.resolve():
        raise PostProcessError(f"拒绝删除输出根之外的路径：{path}")
    if logical:
        if recycle_root is None:
            raise PostProcessError("逻辑删除需要 recycle_root")
        rel = resolved.relative_to(root.resolve())
        target = Path(recycle_root) / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        return claim_and_move(path, target)
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()
    return None


def pre_filter_entries(
    entries: Sequence[ArchiveEntry],
    rules: Sequence[FilterRule],
    *,
    filter_dirs: bool = True,
    match: str = "relative",
) -> List[ArchiveEntry]:
    """前置过滤：按相对路径/文件名预筛压缩包条目，命中的不参与解压。

    与后置过滤的区别只是“在 7z 写盘之前丢掉”，用于跳过无 SE 的 WAV 等。
    去套娃在解压后、后置过滤前执行，只拍平单目录层级；这里挡掉的条目不会占住根层。
    """
    compiled = []
    for rule in rules:
        if not rule.enabled or not rule.pattern:
            continue
        try:
            compiled.append(re.compile(rule.pattern, re.IGNORECASE))
        except re.error as err:
            raise PostProcessError(f"前置过滤正则无效 {rule.pattern!r}: {err}") from err
    if not compiled:
        return list(entries)
    kept: List[ArchiveEntry] = []
    for entry in entries:
        if entry.is_dir and not filter_dirs:
            kept.append(entry)
            continue
        target = entry.name if match == "name" else entry.path
        if any(regex.search(target) for regex in compiled):
            continue
        kept.append(entry)
    return kept


def apply_filter(
    root: Path,
    rules: Sequence[FilterRule],
    *,
    filter_dirs: bool = True,
    recycle_root: Optional[Path] = None,
    logical: bool = True,
    match: str = "relative",
) -> List[FilterHit]:
    """按相对路径匹配后置过滤；命中目录会整棵移走。"""
    root = Path(root)
    compiled = []
    for rule in rules:
        if not rule.enabled or not rule.pattern:
            continue
        try:
            compiled.append((rule.pattern, re.compile(rule.pattern, re.IGNORECASE)))
        except re.error as err:
            raise PostProcessError(f"过滤正则无效 {rule.pattern!r}: {err}") from err
    if not compiled:
        return []

    hits: List[FilterHit] = []
    for current, dirnames, filenames in os.walk(root, topdown=True):
        current_path = Path(current)
        for name in list(dirnames):
            if not filter_dirs:
                continue
            path = current_path / name
            rel = path.relative_to(root).as_posix()
            target = path.name if match == "name" else rel
            for pattern, regex in compiled:
                if regex.search(target):
                    moved = _delete(path, root, recycle_root, logical)
                    hits.append(FilterHit(path=path, rule=pattern, moved_to=moved))
                    dirnames.remove(name)
                    break
        for name in filenames:
            path = current_path / name
            rel = path.relative_to(root).as_posix()
            target = path.name if match == "name" else rel
            for pattern, regex in compiled:
                if regex.search(target):
                    moved = _delete(path, root, recycle_root, logical)
                    hits.append(FilterHit(path=path, rule=pattern, moved_to=moved))
                    break
    return hits
