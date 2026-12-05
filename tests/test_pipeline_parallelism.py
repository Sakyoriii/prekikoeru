"""解压并行触发：条目数 ≥ 4、平均条目 ≥ 阈值、加密包开关、总开关哨兵。"""

from __future__ import annotations

from types import SimpleNamespace

from prekikoeru.app.pipeline import MIN_PARALLEL_ENTRIES, PARALLEL_OFF_MB, Pipeline
from prekikoeru.core.config import AppConfig
from prekikoeru.core.models import ArchiveEntry, ArchiveInfo


def make_pipeline() -> Pipeline:
    config = AppConfig()
    config.extraction.max_parallel = 6
    config.extraction.strategy = "auto"
    config.extraction.thresholds.avg_file_mb = 4.0
    config.extraction.parallel_encrypted = True
    # 这组测试验证阈值策略本身；分类开启后的上限由 classification 测试覆盖。
    config.extraction.classification.enabled = False
    return Pipeline(sevenzip=object(), config=config)


def prepared(
    size_mb: float,
    count: int = 4,
    *,
    encrypted: bool = False,
    header_encrypted: bool = False,
):
    entries = [
        ArchiveEntry(
            path=f"track{i}.wav",
            size=int(size_mb * 1024 * 1024),
            packed_size=int(size_mb * 1024 * 1024),
            encrypted=encrypted,
        )
        for i in range(count)
    ]
    return SimpleNamespace(
        info=ArchiveInfo(entries=entries, header_encrypted=header_encrypted)
    )


def test_single_and_parallel_strategy_override_thresholds():
    pipe = make_pipeline()
    small = prepared(1)
    pipe.config.extraction.strategy = "single"
    assert pipe._parallelism(small) == 1
    pipe.config.extraction.strategy = "parallel"
    assert pipe._parallelism(small) == 6


def test_auto_needs_four_entries_and_four_mb_average():
    pipe = make_pipeline()
    # 平均够大但条目不足 4：不拆
    assert pipe._parallelism(prepared(300, count=3)) == 1
    # 条目够但平均不到 4MB：不拆
    assert pipe._parallelism(prepared(3.9)) == 1
    assert pipe._parallelism(prepared(1)) == 1
    # 边界：条目 = 4、平均 = 4MB 即触发
    assert pipe._parallelism(prepared(4)) == 6
    assert pipe._parallelism(prepared(30)) == 6


def test_force_parallel_and_ratio_fields_no_longer_used():
    pipe = make_pipeline()
    # 旧字段还能写，但不影响决策
    pipe.config.extraction.thresholds.force_parallel_mb = 1
    pipe.config.extraction.thresholds.compression_ratio = 999
    assert pipe._parallelism(prepared(1)) == 1


def test_encrypted_parallel_default_on_and_can_be_disabled():
    pipe = make_pipeline()
    assert pipe._parallelism(prepared(30, encrypted=True)) == 6
    pipe.config.extraction.parallel_encrypted = False
    assert pipe._parallelism(prepared(30, encrypted=True)) == 1


def test_header_encrypted_stays_single():
    pipe = make_pipeline()
    assert pipe._parallelism(prepared(30, header_encrypted=True)) == 1


def test_master_switch_sentinel_forces_single():
    pipe = make_pipeline()
    pipe.config.extraction.thresholds.avg_file_mb = PARALLEL_OFF_MB
    assert pipe._parallelism(prepared(300)) == 1
    schedule = pipe._schedule_info(prepared(300))
    assert "总开关" in schedule.note
    assert schedule.parallelism == 1


def test_schedule_diagnostics_are_complete():
    pipe = make_pipeline()
    schedule = pipe._schedule_info(prepared(5, count=8))
    op = schedule.as_operation()
    assert op["op"] == "classify"
    assert op["parallel"] is True
    assert op["parallelism"] == 6
    assert op["entries"] == 8
    assert op["minEntries"] == MIN_PARALLEL_ENTRIES
    assert op["avgMb"] == 5
    assert op["thresholdMb"] == 4.0
    assert "条目" in op["note"]
