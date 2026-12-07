from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.stages.extract import ExtractStage  # noqa: E402


class FakeSampler:
    def __init__(self, written: int = 0):
        self.written = written

    def total_bytes(self) -> int:
        return self.written


class ProgressHeartbeatTest(unittest.TestCase):
    def test_uses_written_bytes_when_7z_progress_is_silent(self):
        sampler = FakeSampler(0)
        events = []
        stop, thread = ExtractStage._start_progress_heartbeat(
            sampler,
            [SimpleNamespace(size=1000)],
            events.append,
        )
        try:
            time.sleep(0.6)
            sampler.written = 500
            time.sleep(0.7)
        finally:
            stop.set()
            thread.join(timeout=2)

        self.assertTrue(events)
        self.assertEqual(events[-1].percent, 50)
        self.assertEqual(events[-1].message, "按写盘字节估算")

    def test_disabled_without_total(self):
        stop, thread = ExtractStage._start_progress_heartbeat(
            FakeSampler(0), [], lambda progress: None
        )
        self.assertIsNone(stop)
        self.assertIsNone(thread)

    def test_fallback_total_enables_heartbeat_when_entry_sizes_missing(self):
        sampler = FakeSampler(0)
        events = []
        stop, thread = ExtractStage._start_progress_heartbeat(
            sampler,
            [SimpleNamespace(size=0)],
            events.append,
            fallback_total=1000,
        )
        self.assertIsNotNone(stop)
        self.assertIsNotNone(thread)
        try:
            sampler.written = 400
            time.sleep(0.35)
        finally:
            stop.set()
            thread.join(timeout=2)
        self.assertTrue(events)
        self.assertEqual(events[-1].percent, 40)


if __name__ == "__main__":
    unittest.main()
