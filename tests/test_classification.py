from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.classification import (  # noqa: E402
    ArchiveClass,
    classify,
    io_parallel_limit,
    mmt_for,
    parallelism_for,
    st_parallel_limit,
)
from prekikoeru.app.pipeline import Pipeline  # noqa: E402
from prekikoeru.core.config import default_config  # noqa: E402
from prekikoeru.core.models import ArchiveEntry, ArchiveInfo  # noqa: E402


def info(**kwargs) -> ArchiveInfo:
    return ArchiveInfo(**kwargs)


class ClassifyTest(unittest.TestCase):
    def test_copy_is_io(self):
        result = classify(info(format="7z", method="Copy", blocks=1))
        self.assertIs(result.kind, ArchiveClass.IO)
        self.assertEqual(result.gate_mode, "io")

    def test_store_is_io(self):
        result = classify(info(format="zip", method="Store", blocks=1))
        self.assertIs(result.kind, ArchiveClass.IO)

    def test_multi_block_lzma_is_mt(self):
        result = classify(info(format="7z", method="LZMA2:17", blocks=3, solid=False))
        self.assertIs(result.kind, ArchiveClass.MT)
        self.assertEqual(result.gate_mode, "mt")

    def test_solid_is_st_solid(self):
        result = classify(info(format="7z", method="LZMA2:384k", blocks=1, solid=True))
        self.assertIs(result.kind, ArchiveClass.ST_SOLID)
        self.assertEqual(result.gate_mode, "st")

    def test_zip_is_st_non_solid(self):
        result = classify(info(format="zip", method=None, blocks=None, solid=False))
        self.assertIs(result.kind, ArchiveClass.ST_NON_SOLID)

    def test_deflate_is_st_non_solid(self):
        result = classify(info(format="tar", method="Deflate", blocks=None))
        self.assertIs(result.kind, ArchiveClass.ST_NON_SOLID)

    def test_missing_fields_are_conservative(self):
        result = classify(info(format="7z", method=None, blocks=None, solid=False))
        self.assertIs(result.kind, ArchiveClass.ST_SOLID)

    def test_disabled_falls_back(self):
        result = classify(info(format="7z", method="LZMA2:17", blocks=3), enabled=False)
        self.assertIs(result.kind, ArchiveClass.ST_NON_SOLID)


class ParallelismTest(unittest.TestCase):
    def setUp(self):
        self.config = default_config()
        self.config.extraction.task_workers = 2
        self.config.extraction.global_7z_limit = 6
        self.config.extraction.classification.st_parallel = 6
        self.config.extraction.max_parallel = 6

    def test_p_st_cap(self):
        self.assertEqual(st_parallel_limit(self.config, 2, cpu_count=20), 6)
        self.assertEqual(st_parallel_limit(self.config, 2, cpu_count=8), 6)
        self.assertEqual(st_parallel_limit(self.config, 2, cpu_count=4), 2)
        self.config.extraction.global_7z_limit = 4
        self.assertEqual(st_parallel_limit(self.config, 2, cpu_count=20), 4)
        self.config.extraction.classification.st_parallel = 3
        self.assertEqual(st_parallel_limit(self.config, 2, cpu_count=20), 3)

    def test_io_parallel_cap(self):
        self.assertEqual(io_parallel_limit(self.config, 2, cpu_count=20), 6)
        self.assertEqual(io_parallel_limit(self.config, 2, cpu_count=4), 2)
        self.config.extraction.classification.io_parallel = 1
        self.assertEqual(io_parallel_limit(self.config, 2, cpu_count=20), 1)

    def test_class_parallelism_is_capped_not_forced(self):
        mt = classify(info(format="7z", method="LZMA2:17", blocks=3))
        solid = classify(info(format="7z", method="LZMA2:17", blocks=1, solid=True))
        io = classify(info(format="7z", method="Copy"))
        st = classify(info(format="zip"))
        self.assertEqual(parallelism_for(mt, self.config, 2, cpu_count=20), 1)
        self.assertEqual(parallelism_for(solid, self.config, 2, cpu_count=20), 1)
        self.assertEqual(parallelism_for(io, self.config, 2, cpu_count=20), 6)
        self.assertEqual(parallelism_for(st, self.config, 2, cpu_count=20), 6)

    def test_small_files_keep_p_one(self):
        st = classify(info(format="zip"))
        io = classify(info(format="7z", method="Copy"))
        self.assertEqual(
            parallelism_for(st, self.config, 2, cpu_count=20, base_parallelism=1), 1
        )
        self.assertEqual(
            parallelism_for(io, self.config, 2, cpu_count=20, base_parallelism=1), 1
        )

    def test_single_strategy_forces_one(self):
        self.config.extraction.strategy = "single"
        st = classify(info(format="zip"))
        io = classify(info(format="7z", method="Copy"))
        self.assertEqual(parallelism_for(st, self.config, 2, cpu_count=20), 1)
        self.assertEqual(parallelism_for(io, self.config, 2, cpu_count=20), 1)

    def test_mmt_policy_default_and_conservative(self):
        mt = classify(info(format="7z", method="LZMA2:17", blocks=3))
        st = classify(info(format="zip"))
        self.assertIsNone(mmt_for(mt, self.config))
        self.assertIsNone(mmt_for(st, self.config))
        self.config.extraction.classification.mmt_mt = "4"
        self.config.extraction.classification.mmt_st = "1"
        self.assertEqual(mmt_for(mt, self.config), 4)
        self.assertEqual(mmt_for(st, self.config), 1)


class PipelineScheduleTest(unittest.TestCase):
    def setUp(self):
        # 并行上限 = min(配置, M, cores-2)，在 2 核 CI 机器上会压到 2；
        # 这里固定 cpu_count，让断言不受机器核数影响。
        self._cpu_count = mock.patch("os.cpu_count", return_value=20)
        self._cpu_count.start()
        self.addCleanup(self._cpu_count.stop)

        self.config = default_config()
        self.config.extraction.task_workers = 2
        self.config.extraction.global_7z_limit = 6
        self.config.extraction.max_parallel = 6
        self.pipeline = Pipeline(
            sevenzip=object(), config=self.config, task_workers=2
        )

    def schedule(self, archive_info):
        return self.pipeline._schedule(SimpleNamespace(info=archive_info))

    def test_mt_is_single_exclusive_with_default_mmt(self):
        classification, parallelism, mmt, mode = self.schedule(
            info(format="7z", method="LZMA2:17", blocks=3, solid=False)
        )
        self.assertIs(classification.kind, ArchiveClass.MT)
        self.assertEqual(parallelism, 1)
        self.assertIsNone(mmt)
        self.assertEqual(mode, "mt")

    def test_small_st_non_solid_stays_one(self):
        classification, parallelism, mmt, mode = self.schedule(
            info(format="zip", method=None, blocks=None, solid=False)
        )
        self.assertIs(classification.kind, ArchiveClass.ST_NON_SOLID)
        self.assertEqual(parallelism, 1)
        self.assertIsNone(mmt)
        self.assertEqual(mode, "st")

    def test_large_st_non_solid_hits_cap(self):
        entries = [
            ArchiveEntry(path=f"big{i}.bin", size=300_000_000, packed_size=300_000_000)
            for i in range(4)
        ]
        classification, parallelism, mmt, mode = self.schedule(
            info(format="zip", solid=False, entries=entries)
        )
        self.assertIs(classification.kind, ArchiveClass.ST_NON_SOLID)
        self.assertEqual(parallelism, 6)
        self.assertIsNone(mmt)
        self.assertEqual(mode, "st")

    def test_small_io_stays_one(self):
        classification, parallelism, mmt, mode = self.schedule(
            info(format="7z", method="Copy", blocks=2, solid=False)
        )
        self.assertIs(classification.kind, ArchiveClass.IO)
        self.assertEqual(parallelism, 1)
        self.assertIsNone(mmt)
        self.assertEqual(mode, "io")

    def test_large_io_hits_cap(self):
        entries = [
            ArchiveEntry(path=f"big{i}.bin", size=300_000_000, packed_size=300_000_000)
            for i in range(4)
        ]
        classification, parallelism, mmt, mode = self.schedule(
            info(format="7z", method="Copy", blocks=2, solid=False, entries=entries)
        )
        self.assertIs(classification.kind, ArchiveClass.IO)
        self.assertEqual(parallelism, 6)
        self.assertIsNone(mmt)
        self.assertEqual(mode, "io")

    def test_schedule_operation_has_diagnostics(self):
        entries = [
            ArchiveEntry(path=f"t{i}.wav", size=5 * 1024 * 1024, packed_size=5 * 1024 * 1024)
            for i in range(8)
        ]
        schedule = self.pipeline._schedule_info(
            SimpleNamespace(info=info(format="zip", solid=False, entries=entries))
        )
        op = schedule.as_operation()
        self.assertEqual(op["parallelism"], 6)
        self.assertTrue(op["parallel"])
        self.assertEqual(op["entries"], 8)
        self.assertEqual(op["minEntries"], 4)
        self.assertAlmostEqual(op["avgMb"], 5.0)
        self.assertIn("≥", op["note"])

    def test_mt_operation_marks_internal_threads(self):
        schedule = self.pipeline._schedule_info(
            SimpleNamespace(
                info=info(format="7z", method="LZMA2:17", blocks=3, solid=False)
            )
        )
        op = schedule.as_operation()
        self.assertFalse(op["parallel"])
        self.assertTrue(op["internalThreads"])

    def test_mt_exclusive_can_be_disabled(self):
        self.config.extraction.classification.mt_exclusive = False
        _, _, _, mode = self.schedule(
            info(format="7z", method="LZMA2:17", blocks=3, solid=False)
        )
        self.assertEqual(mode, "st")


if __name__ == "__main__":
    unittest.main()
