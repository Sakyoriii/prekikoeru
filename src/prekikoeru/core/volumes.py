from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, Optional, Sequence, Tuple

_RAR_PART = re.compile(r"^(?P<stem>.+?)\.part(?P<num>\d+)(?:\.rar)?$", re.IGNORECASE)
_ZIP_LEGACY = re.compile(r"^(?P<stem>.+?)\.z(?P<num>\d{2})$", re.IGNORECASE)
_NUMERIC = re.compile(r"^(?P<stem>.+?)\.(?P<num>\d{2,4})$")
_RAR_OLD = re.compile(r"^(?P<stem>.+?)\.r(?P<num>\d{2,3})$", re.IGNORECASE)


@dataclass(frozen=True)
class VolumeSet:
    """一个分卷家族的分析结果（纯路径逻辑，不碰文件内容）。"""

    kind: str  # numeric | zip_legacy | rar | rar_old
    family: str
    entry_point: Path
    paths: Tuple[Path, ...]
    numbers: Tuple[int, ...]
    missing: Tuple[int, ...] = ()
    note: str = ""

    @property
    def complete(self) -> bool:
        return not self.missing

    @property
    def count(self) -> int:
        return len(self.paths)

    @property
    def missing_is_prefix(self) -> bool:
        """缺失编号是否只落在 1..最小卷之前。

        编号从中间开始（例如只有 .77）时，既可能是改名/随意改后缀的单包，
        也可能是编号被整体平移过的真分卷，光看文件名分不出来。
        """
        if not self.missing or not self.numbers:
            return False
        return tuple(self.missing) == tuple(range(1, min(self.numbers)))


def _dedupe(paths: Iterable[Path]) -> Tuple[Path, ...]:
    seen = set()
    result = []
    for path in paths:
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        result.append(path)
    return tuple(result)


def _missing_from_one(numbers: Sequence[int]) -> Tuple[int, ...]:
    if not numbers:
        return ()
    present = set(numbers)
    top = max(present)
    return tuple(n for n in range(1, top + 1) if n not in present)


def _group_by_stem(paths: Iterable[Path], pattern: re.Pattern) -> Dict[str, Dict[int, Path]]:
    groups: Dict[str, Dict[int, Path]] = {}
    for path in paths:
        match = pattern.match(path.name)
        if not match:
            continue
        stem = match.group("stem")
        number = int(match.group("num"))
        groups.setdefault(stem, {})[number] = path
    return groups


def analyze_volume_set(paths: Sequence[Path], target: Path) -> Optional[VolumeSet]:
    """从同目录候选文件中识别 target 所属的分卷家族。

    返回值未找到家族时为 None。缺失卷通过 missing 暴露，调用方应拒绝解压。
    """

    paths = _dedupe(Path(p) for p in paths if p.is_file() or p.exists())
    if not paths:
        return None

    # 1) RAR: name.part1.rar / name.part01.rar / name.part1
    rar_groups = _group_by_stem(paths, _RAR_PART)
    target_match = _RAR_PART.match(target.name)
    if target_match:
        stem = target_match.group("stem")
        group = rar_groups.get(stem)
        if group:
            numbers = sorted(group)
            ordered = tuple(group[n] for n in numbers)
            return VolumeSet(
                kind="rar",
                family=stem,
                entry_point=group[min(numbers)],
                paths=ordered,
                numbers=tuple(numbers),
                missing=_missing_from_one(numbers),
            )

    # 2) 老式 RAR: name.rar + name.r00, name.r01 ...
    target_lower = target.name.lower()
    old_rar = {p.name.lower(): p for p in paths}
    old_groups: Dict[str, Dict[int, Path]] = {}
    for path in paths:
        match = _RAR_OLD.match(path.name)
        if not match:
            continue
        # .rar 是第 0 段，.r00 是第 1 段，.r01 是第 2 段...
        old_groups.setdefault(match.group("stem").lower(), {})[int(match.group("num")) + 1] = path
    target_old = _RAR_OLD.match(target.name)
    if target_lower.endswith(".rar") or target_old:
        stem = target.name[:-4].lower() if target_lower.endswith(".rar") else target_old.group("stem").lower()
        group = old_groups.get(stem)
        if group:
            numbers = sorted(group)
            ordered = tuple(group[n] for n in numbers)
            entry = old_rar.get(f"{stem}.rar")
            if entry is not None:
                return VolumeSet(
                    kind="rar_old",
                    family=stem,
                    entry_point=entry,
                    paths=(entry,) + ordered,
                    numbers=tuple(sorted({0, *numbers})),
                    missing=tuple(n for n in range(0, max(numbers) + 1) if n and n not in set(numbers)),
                )

    # 3) 老式 ZIP: name.z01, name.z02 ... + name.zip
    zip_groups: Dict[str, Dict[int, Path]] = {}
    for path in paths:
        match = _ZIP_LEGACY.match(path.name)
        if match:
            zip_groups.setdefault(match.group("stem"), {})[int(match.group("num"))] = path
    target_zip_match = _ZIP_LEGACY.match(target.name)
    target_is_zip = target.name.lower().endswith(".zip")
    family = None
    if target_zip_match:
        family = target_zip_match.group("stem")
    elif target_is_zip:
        family = target.name[:-4]
    if family and family in zip_groups:
        group = zip_groups[family]
        numbers = sorted(group)
        ordered = tuple(group[n] for n in numbers)
        last_zip = next((p for p in paths if p.name.lower() == f"{family.lower()}.zip"), None)
        if last_zip is not None:
            ordered = ordered + (last_zip,)
        else:
            ordered = ordered
        return VolumeSet(
            kind="zip_legacy",
            family=family,
            entry_point=last_zip or group[min(numbers)],
            paths=ordered,
            numbers=tuple(numbers),
            missing=_missing_from_one(numbers),
            note="missing final .zip" if last_zip is None else "",
        )

    # 4) 数字卷: name.001 / name.7z.001 / name.zip.001（2~4 位）
    numeric_groups = _group_by_stem(paths, _NUMERIC)
    target_num = _NUMERIC.match(target.name)
    if target_num:
        stem = target_num.group("stem")
        group = numeric_groups.get(stem)
        if group:
            numbers = sorted(group)
            ordered = tuple(group[n] for n in numbers)
            return VolumeSet(
                kind="numeric",
                family=stem,
                entry_point=group[min(numbers)],
                paths=ordered,
                numbers=tuple(numbers),
                missing=_missing_from_one(numbers),
            )

    return None
