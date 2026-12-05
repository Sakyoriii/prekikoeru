"""解压并行度策略：strategy / 平均大小 / 压缩率 / 加密。"""

from __future__ import annotations

from types import SimpleNamespace

from prekikoeru.app.pipeline import Pipeline
from prekikoeru.core.config import AppConfig
from prekikoeru.core.models import ArchiveEntry, ArchiveInfo


def make_pipeline() -> Pipeline:
    config = AppConfig()
    config.extraction.max_parallel = 6
    config.extraction.strategy = "auto"
    config.extraction.thresholds.avg_file_mb = 25.6
    config.extraction.thresholds.compression_ratio = 50
    config.extraction.thresholds.force_parallel_mb = 200
    return Pipeline(sevenzip=object(), config=config)


def prepared(size_mb: float, count: int = 4, *, encrypted: bool = False):
    entries = [
        ArchiveEntry(
            path=f"track{i}.wav",
            size=int(size_mb * 1024 * 1024),
            packed_size=int(size_mb * 1024 * 1024),
            encrypted=encrypted,
        )
        for i in range(count)
    ]
    return SimpleNamespace(info=ArchiveInfo(entries=entries))


def test_single_and_parallel_strategy_override_thresholds():
    pipe = make_pipeline()
    small = prepared(1)
    pipe.config.extraction.strategy = "single"
    assert pipe._parallelism(small) == 1
    pipe.config.extraction.strategy = "parallel"
    assert pipe._parallelism(small) == 6


def test_auto_uses_avg_size_and_ratio_for_unencrypted():
    pipe = make_pipeline()
    assert pipe._parallelism(prepared(1)) == 1
    assert pipe._parallelism(prepared(300)) == 6
    assert pipe._parallelism(prepared(30)) == 6


def test_auto_keeps_encrypted_single():
    pipe = make_pipeline()
    assert pipe._parallelism(prepared(300, encrypted=True)) == 1
