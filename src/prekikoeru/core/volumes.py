from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, Optional, Sequence, Tuple

_RAR_PART = re.compile(r"^(?P<stem>.+?)\.part(?P<num>\d+)(?:\.rar)?$", re.IGNORECASE)
_ZIP_LEGACY = re.compile(r"^(?P<stem>.+?)\.z(?P<num>\d{2})$", re.IGNORECASE)
_NUMERIC = re.compile(r"^(?P<stem>.+?)\.(?P<num>\d{2,4})$")
_RAR_OLD = re.compile(r"^(?P<stem>.+?)\.r(?P<num>\d{2,3})$", re.IGNORECASE)

# 改名分卷：0721.114514 / 0721.1919 / 0721.810，后缀 2–6 位数字。
_RENAMED_SUFFIX = re.compile(r"^\.(?P<num>\d{2,6})$")
# 已经是规范分卷名（arc.7z.001 / arc.z01 / arc.r00 / arc.part1.rar）时不算改名分卷。
_KNOWN_VOLUME_NAME = re.compile(
    r"\.(?:7z|zip|rar)\.\d{2,4}$|\.z\d{2}$|\.r\d{2,3}$|\.part\d+(?:\.rar)?$",
    re.IGNORECASE,
)
_BAT_REN = re.compile(
    r"^\s*ren(?:ame)?\s+\*\.(?P<src>[A-Za-z0-9._-]+)\s+\*\.(?P<dst>(?:7z|zip|rar)(?:\.\d{3})?)\s*$",
    re.IGNORECASE,
)
_MAGIC_KINDS = (
    (b"7z\xbc\xaf\x27\x1c", "7z"),
    (b"PK\x03\x04", "zip"),
    (b"PK\x05\x06", "zip"),
    (b"PK\x07\x08", "zip"),
    (b"Rar!\x1a\x07", "rar"),
)
_OBFUSCATED_EXT_TOKENS = frozenset({"z", "zi", "zip", "zp", "7", "7z", "r", "ra", "rar"})

# 改名分卷的启发式下限：太小/等大的普通文件不参与猜测。
RENAMED_VOLUME_MIN_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True)
class RenamedVolumeSet:
    """一份改名分卷的物化方案（只描述，不复制、不改原文件）。"""

    kind: str  # bat | magic
    entry: Path
    members: Tuple[Path, ...]
    canonical: Tuple[str, ...]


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


def _plausible_numeric_family(numbers: Sequence[int]) -> bool:
    """数字后缀是否像一个真实分卷家族。

    只看同 stem 会把 ``0721.810`` 和 ``0721.1919`` 这种“改名文件”拼成
    {810, 1919}，再算出缺 1…1918。这里要求编号足够密：
    相邻间隔 ≤ 2，或整体跨度不超过条目数的 3 倍。
    """
    if len(numbers) <= 1:
        return True
    gaps = [later - earlier for earlier, later in zip(numbers, numbers[1:])]
    if max(gaps) <= 2:
        return True
    return numbers[-1] - numbers[0] <= 3 * len(numbers)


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


def archive_magic_kind(path: Path) -> Optional[str]:
    """7z / zip 的文件头；不认识返回 None。"""
    try:
        with open(path, "rb") as file:
            head = file.read(8)
    except OSError:
        return None
    for magic, kind in _MAGIC_KINDS:
        if head.startswith(magic):
            return kind
    return None


def is_known_volume_name(name: str) -> bool:
    """已经是 arc.7z.001 / arc.z01 / arc.r00 这类规范分卷名。"""
    return bool(_KNOWN_VOLUME_NAME.search(name))


def _read_rename_script(path: Path) -> Dict[str, str]:
    """只读解析 .bat 里的 `ren *.a *.7z.001`；不执行脚本。"""
    try:
        if path.stat().st_size > 64 * 1024:
            return {}
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return {}
    mapping: Dict[str, str] = {}
    for line in text.splitlines():
        match = _BAT_REN.match(line)
        if match:
            mapping[match.group("src").lower().lstrip(".")] = match.group("dst").lower()
    return mapping


def _looks_like_obfuscated_ext(mid: str) -> bool:
    """判断分卷中间后缀是否像被混淆/截断的压缩扩展名（如 z / z i p / z删ip / 7删z）。"""
    text = mid.strip()
    if not text or len(text) > 24:
        return False
    alnum = "".join(ch for ch in text.lower() if ch.isascii() and ch.isalnum())
    if alnum in _OBFUSCATED_EXT_TOKENS:
        return True
    return len(alnum) <= 10 and alnum.startswith(("zip", "7z", "rar"))


def _split_numeric_volume(name: str) -> Optional[Tuple[str, str, int]]:
    """把 ``base.mid.001`` 或 ``base.001`` 拆成 (base, mid, num)。"""
    match = _NUMERIC.match(name)
    if not match:
        return None
    stem = match.group("stem")
    num = int(match.group("num"))
    if "." in stem:
        base, mid = stem.rsplit(".", 1)
        if _looks_like_obfuscated_ext(mid):
            return base, mid, num
    return stem, "", num


def _detect_obfuscated_numeric_volumes(
    files: Sequence[Path],
    target: Path,
) -> Optional[RenamedVolumeSet]:
    """识别带连续数字卷号但中间后缀被混淆或不一致的分卷。

    典型场景：
    - ``114514.z.001``–``114514.z.005`` + ``114514.z i p.006``
    - ``foo.z删ip.001``–``foo.z删ip.003`` / ``foo.7删z.001``–``foo.7删z.002``
    - ``foo.zip.001`` + ``foo.z i p.002``
    """
    parsed_target = _split_numeric_volume(target.name)
    if parsed_target is None:
        return None
    target_base, _target_mid, _target_num = parsed_target
    base_key = target_base.lower()

    by_num: Dict[int, Tuple[Path, str]] = {}
    for path in files:
        parsed = _split_numeric_volume(path.name)
        if parsed is None:
            continue
        base, mid, num = parsed
        if base.lower() != base_key:
            continue
        if num in by_num:
            # 同一 base 存在重复卷号（例如同时有 .7z.001 和 .zip.001），拒绝合并
            return None
        by_num[num] = (path, mid)

    if len(by_num) < 2:
        return None
    numbers = sorted(by_num)
    if numbers != list(range(1, len(numbers) + 1)):
        return None
    members = tuple(by_num[n][0] for n in numbers)
    if target not in members:
        return None
    # 纯裸数字分卷（foo.001/foo.002）交由 7z 原生处理，不建临时硬链接。
    if all(by_num[n][1] == "" for n in numbers):
        return None

    kind = archive_magic_kind(members[0])
    if kind not in {"7z", "zip", "rar"}:
        return None

    canonical = tuple(f"{target_base}.{kind}.{num:03d}" for num in numbers)
    # 全部成员已是规范分卷名（如 foo.zip.001..006）时无需物化。
    if all(member.name.lower() == canon.lower() for member, canon in zip(members, canonical)):
        return None

    try:
        sizes = [member.stat().st_size for member in members]
    except OSError:
        return None
    if min(sizes) <= 0 or sizes[-1] > sizes[0] or len(set(sizes[:-1])) != 1:
        return None

    return RenamedVolumeSet("obfuscated_numeric", members[0], members, canonical)


def detect_renamed_volume_set(
    files: Sequence[Path],
    target: Path,
    *,
    min_part_bytes: int = RENAMED_VOLUME_MIN_BYTES,
) -> Optional[RenamedVolumeSet]:
    """识别“改名分卷”并给出规范名方案。

    优先读同目录 .bat 的 ren 映射；其次识别带连续数字卷号但中间后缀被混淆/不一致的
    分卷（如 .z.001–.005 + .z i p.006）；最后退化为
    “唯一带 7z/zip 魔数的成员 = 第一卷，其余按大小降序，除最后一卷外等大”。
    只返回方案，不物化、不改名；无法确定顺序时返回 None（调用方不应猜）。
    """
    target = Path(target)
    if not target.is_file():
        return None
    files = [Path(path) for path in files if Path(path).is_file()]
    if target not in files:
        return None

    known = is_known_volume_name(target.name)

    # 1) .bat 改名表（uploader 写的，最可靠）
    if not known:
        for script in sorted(path for path in files if path.suffix.lower() == ".bat"):
            mapping = _read_rename_script(script)
            if not mapping:
                continue
            chosen: Dict[str, Path] = {}
            for path in files:
                key = path.suffix.lower().lstrip(".")
                if key in mapping and path.stem.lower() == target.stem.lower():
                    chosen[key] = path
            target_key = target.suffix.lower().lstrip(".")
            if len(chosen) < 2 or target_key not in chosen:
                continue
            numbered = []
            for key, destination in mapping.items():
                if key not in chosen:
                    continue
                match = re.match(r"^(7z|zip|rar)(?:\.(\d{3}))?$", destination, re.IGNORECASE)
                if not match or match.group(2) is None:
                    continue
                kind = match.group(1).lower()
                number = int(match.group(2))
                source = chosen[key]
                numbered.append((number, source, f"{source.stem}.{kind}.{number:03d}"))
            if len(numbered) < 2:
                continue
            numbered.sort(key=lambda item: item[0])
            numbers = [item[0] for item in numbered]
            # 7z 只认从 .001 开始、连续编号的卷；缺号/错号交给普通探测报缺卷。
            if numbers != list(range(1, len(numbers) + 1)):
                continue
            members = tuple(item[1] for item in numbered)
            canonical = tuple(item[2] for item in numbered)
            if target not in members or len(set(canonical)) != len(canonical):
                continue
            return RenamedVolumeSet("bat", members[0], members, canonical)

    # 2) 中间后缀被混淆/混杂的数字分卷（如 .z.001–005 + .z i p.006）
    obfuscated = _detect_obfuscated_numeric_volumes(files, target)
    if obfuscated is not None:
        return obfuscated

    if known:
        return None

    # 3) 魔数 + 大小启发式
    groups: Dict[str, list] = {}
    for path in files:
        if _RENAMED_SUFFIX.match(path.suffix):
            groups.setdefault(path.stem.lower(), []).append(path)
    group = groups.get(target.stem.lower(), [])
    if len(group) < 2 or target not in group:
        return None
    magic = [
        (archive_magic_kind(path), path)
        for path in group
        if archive_magic_kind(path) in {"7z", "zip"}
    ]
    if len(magic) != 1:
        return None
    kind, first = magic[0]
    if first.stat().st_size < min_part_bytes:
        return None
    rest = sorted(
        (path for path in group if path != first),
        key=lambda path: path.stat().st_size,
        reverse=True,
    )
    members = (first, *rest)
    sizes = [path.stat().st_size for path in members]
    # 分卷规则：第一卷与中间卷等大，最后一卷最小；不满足就不猜。
    if sizes[-1] > sizes[0] or len(set(sizes[:-1])) != 1:
        return None
    # 两个以上等大的中间卷无法只靠大小定序（.bat 才能给出顺序），不猜。
    if len(members) > 3:
        return None
    canonical = tuple(
        f"{target.stem}.{kind}.{index:03d}" for index in range(1, len(members) + 1)
    )
    return RenamedVolumeSet("magic", first, members, canonical)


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
            if not _plausible_numeric_family(numbers):
                return None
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
