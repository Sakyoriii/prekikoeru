from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.scheduling import GlobalExtractionLimiter  # noqa: E402
from prekikoeru.app.stages.extract import ExtractStage  # noqa: E402
from prekikoeru.core.models import ArchiveEntry, ArchiveInfo  # noqa: E402
from prekikoeru.infra.sevenzip.adapter import ExtractResult, PreparedArchive  # noqa: E402


class RecordingSevenZip:
    def __init__(self, entries):
        self.entries = entries
        self.active = 0
        self.peak = 0
        self.mmt_values = []
        self._lock = threading.Lock()

    def extract(self, archive, dest, **kwargs):
        with self._lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
            self.mmt_values.append(kwargs.get("mmt"))
        try:
            time.sleep(0.04)
            selected = kwargs.get("entries")
            if selected is None:
                selected = [entry.path for entry in self.entries]
            for path in selected:
                target = Path(dest) / path
                target.parent.mkdir(parents=True, exist_ok=True)
                entry = next((e for e in self.entries if e.path == path), None)
                target.write_bytes(b"x" * (entry.size if entry else 0))
            return ExtractResult(0, Path(dest))
        finally:
            with self._lock:
                self.active -= 1


class ExtractLimiterTest(unittest.TestCase):
    def test_parallel_extract_observes_global_limit(self):
        entries = [
            ArchiveEntry(path=f"f{index}.bin", size=4)
            for index in range(6)
        ]
        info = ArchiveInfo(path=Path("a.7z"), format="7z", solid=False, entries=entries)
        prepared = PreparedArchive(path=Path("a.7z"), info=info)
        sevenzip = RecordingSevenZip(entries)
        limiter = GlobalExtractionLimiter(2)

        with tempfile.TemporaryDirectory() as tmp:
            stage = ExtractStage(
                sevenzip,
                Path(tmp),
                max_parallel=4,
                limiter=limiter,
                mmt=1,
            )
            outcome = stage.run(prepared, "task-1")
            self.assertTrue(outcome.output_dir.exists())
            for entry in entries:
                self.assertEqual((outcome.output_dir / entry.path).stat().st_size, entry.size)

        self.assertLessEqual(sevenzip.peak, 2)
        self.assertGreater(sevenzip.peak, 1)
        self.assertEqual(limiter.active, 0)
        self.assertTrue(sevenzip.mmt_values)
        self.assertTrue(all(value == 1 for value in sevenzip.mmt_values))

    def test_two_stages_share_one_global_limit(self):
        entries = [ArchiveEntry(path=f"f{index}.bin", size=4) for index in range(6)]
        info = ArchiveInfo(path=Path("a.7z"), format="7z", solid=False, entries=entries)
        prepared = PreparedArchive(path=Path("a.7z"), info=info)
        sevenzip = RecordingSevenZip(entries)
        limiter = GlobalExtractionLimiter(3)
        errors = []

        with tempfile.TemporaryDirectory() as tmp:
            stages = [
                ExtractStage(
                    sevenzip,
                    Path(tmp) / f"out{index}",
                    max_parallel=4,
                    limiter=limiter,
                )
                for index in range(2)
            ]

            def run_stage(stage):
                try:
                    stage.run(prepared, f"task-{id(stage)}")
                except BaseException as err:  # noqa: BLE001
                    errors.append(err)

            threads = [threading.Thread(target=run_stage, args=(stage,)) for stage in stages]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

        self.assertEqual(errors, [])
        self.assertLessEqual(sevenzip.peak, 3)
        self.assertEqual(limiter.active, 0)


if __name__ == "__main__":
    unittest.main()
