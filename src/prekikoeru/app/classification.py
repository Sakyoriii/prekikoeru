"""按包结构把归档分成 MT / ST-solid / ST-non-solid / IO。

分类只看 `7z l -slt` 的档案级字段，不做解压试探：
- MT：7z 自己能多线程（多 block + LZMA/LZMA2/BCJ），P=1、独占、默认 -mmt；
- ST-solid：真单流，P=1、共享、-mmt=1；
- ST-non-solid：可按条目并行，P=p_st、共享、-mmt=1；
- IO：Copy/Store，磁盘-bound，P=1、低并发、-mmt=1。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from enum import Enum
from typing import Optional

from prekikoeru.core.config import AppConfig
from prekikoeru.core.models import ArchiveInfo


class ArchiveClass(str, Enum):
    MT = "mt"
    ST_SOLID = "st_solid"
    ST_NON_SOLID = "st_non_solid"
    IO = "io"


@dataclass(frozen=True)
class Classification:
    kind: ArchiveClass
    method: Optional[str] = None
    blocks: Optional[int] = None
    solid: bool = False
    reason: str = ""

    @property
    def gate_mode(self) -> str:
        return {"mt": "mt", "io": "io"}.get(self.kind.value, "st")

    @property
    def label(self) -> str:
        return {
            ArchiveClass.MT: "MT",
            ArchiveClass.ST_SOLID: "ST-solid",
            ArchiveClass.ST_NON_SOLID: "ST-non-solid",
            ArchiveClass.IO: "IO",
        }[self.kind]


def classify(info: ArchiveInfo, *, enabled: bool = True) -> Classification:
    method = (info.method or "").strip()
    lowered = method.casefold()
    blocks = info.blocks
    solid = bool(info.solid)
    fmt = (info.format or "").strip().casefold()
    if not enabled:
        return Classification(
            ArchiveClass.ST_NON_SOLID,
            method=method or None,
            blocks=blocks,
            solid=solid,
            reason="classification disabled",
        )
    if lowered.startswith(("copy", "store")):
        return Classification(ArchiveClass.IO, method, blocks, solid, "Copy/Store")
    if (blocks or 1) > 1 and ("lzma" in lowered or "bcj" in lowered):
        return Classification(ArchiveClass.MT, method, blocks, solid, "multi-block LZMA/BCJ")
    if solid:
        return Classification(ArchiveClass.ST_SOLID, method, blocks, solid, "solid")
    if fmt in {"rar", "zip"} or "deflate" in lowered:
        return Classification(
            ArchiveClass.ST_NON_SOLID, method, blocks, solid, "entry-parallel format"
        )
    return Classification(ArchiveClass.ST_SOLID, method, blocks, solid, "conservative")


def _parallel_cap(config: AppConfig, configured: int, cpu_count: Optional[int]) -> int:
    cores = int(cpu_count if cpu_count is not None else (os.cpu_count() or 4))
    return max(
        1,
        min(
            configured,
            config.extraction.global_7z_limit,
            max(1, cores - 2),
        ),
    )


def st_parallel_limit(
    config: AppConfig,
    task_workers: Optional[int] = None,
    *,
    cpu_count: Optional[int] = None,
) -> int:
    """p_st_cap = min(st_parallel, M, cores-2)；st_parallel 是上限，不是固定值。"""
    return _parallel_cap(
        config, config.extraction.classification.st_parallel, cpu_count
    )


def io_parallel_limit(
    config: AppConfig,
    task_workers: Optional[int] = None,
    *,
    cpu_count: Optional[int] = None,
) -> int:
    """p_io_cap = min(io_parallel, M, cores-2)；io_parallel 是上限，不是固定值。"""
    return _parallel_cap(
        config, config.extraction.classification.io_parallel, cpu_count
    )


def parallelism_for(
    classification: Classification,
    config: AppConfig,
    task_workers: Optional[int] = None,
    *,
    cpu_count: Optional[int] = None,
    base_parallelism: Optional[int] = None,
) -> int:
    """P = min(V2 自动 P, 分类上限)。小文件 V2 P=1，所以仍然只起 1 个 7z。"""
    if config.extraction.strategy == "single":
        return 1
    if classification.kind is ArchiveClass.ST_NON_SOLID:
        cap = st_parallel_limit(config, task_workers, cpu_count=cpu_count)
    elif classification.kind is ArchiveClass.IO:
        cap = io_parallel_limit(config, task_workers, cpu_count=cpu_count)
    else:
        return 1
    base = config.extraction.max_parallel if base_parallelism is None else base_parallelism
    return max(1, min(int(base), cap))


def _mmt_value(raw: object) -> Optional[int]:
    text = str(raw if raw is not None else "default").strip()
    if text == "default":
        return None
    try:
        return int(text)
    except ValueError:
        return None


def mmt_for(classification: Classification, config: AppConfig) -> Optional[int]:
    """MT 用 mmt_mt；ST/IO 用 mmt_st。默认都是 default（不传 -mmt），
    保守预设设成 "1" 时才追加 -mmt=1。"""
    classification_config = config.extraction.classification
    if classification.kind is ArchiveClass.MT:
        return _mmt_value(classification_config.mmt_mt)
    return _mmt_value(classification_config.mmt_st)


def describe(classification: Classification) -> dict:
    return {
        "class": classification.kind.value,
        "label": classification.label,
        "method": classification.method,
        "blocks": classification.blocks,
        "solid": classification.solid,
        "reason": classification.reason,
    }
