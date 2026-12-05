"""真实写入速度采样（GetProcessIoCounters）的测试。"""

from __future__ import annotations

import os
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from prekikoeru.infra.sevenzip.adapter import SevenZip
from prekikoeru.infra.sevenzip.runner import ProcessResult
from prekikoeru.infra.sevenzip.speed import ProcessIoSampler, read_write_bytes

WINDOWS = sys.platform == "win32"


class FakeRunner:
    def __init__(self) -> None:
        self.calls = []

    def run(self, args, **kwargs):
        self.calls.append((list(args), kwargs))
        return ProcessResult(0)


class ReadWriteBytesTest(unittest.TestCase):
    @unittest.skipUnless(WINDOWS, "GetProcessIoCounters 只在 Windows 上有")
    def test_reads_own_process_counter(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "blob.bin"
            path.write_bytes(b"x" * (4 << 20))
            written = read_write_bytes(os.getpid())
        self.assertIsNotNone(written)
        self.assertGreater(written, 0)

    def test_invalid_pid_is_none(self):
        self.assertIsNone(read_write_bytes(0))
        self.assertIsNone(read_write_bytes(-1))


class SamplerTest(unittest.TestCase):
    def test_idle_sampler_reports_zero(self):
        sampler = ProcessIoSampler(interval=0.1)
        self.assertEqual(sampler.mbps(), 0.0)
        self.assertEqual(sampler.total_bytes(), 0)

    @unittest.skipUnless(WINDOWS, "需要 Windows 的进程 IO 计数")
    def test_reports_speed_while_writing(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "blob.bin"
            sampler = ProcessIoSampler(interval=0.15, window=3).start()
            try:
                sampler.add(os.getpid())
                chunk = b"x" * (2 << 20)
                with path.open("wb") as fh:
                    for _ in range(6):
                        fh.write(chunk)
                        fh.flush()
                        time.sleep(0.06)
                time.sleep(0.5)
            finally:
                sampler.stop()
        self.assertGreater(sampler.total_bytes(), 0)
        self.assertGreaterEqual(sampler.mbps(), 0.0)

    def test_add_ignores_invalid_pid(self):
        sampler = ProcessIoSampler(interval=0.1)
        sampler.add(0)
        self.assertEqual(sampler.total_bytes(), 0)


class HookPlumbingTest(unittest.TestCase):
    def test_extract_forwards_spawn_hook(self):
        runner = FakeRunner()
        client = SevenZip(Path("7z.exe"), runner=runner)
        seen = []

        def hook(pid):
            seen.append(pid)

        with TemporaryDirectory() as tmp:
            client.extract(
                Path("a.7z"),
                Path(tmp),
                password=None,
                on_spawn=hook,
            )
        kwargs = runner.calls[0][1]
        self.assertIs(kwargs["on_spawn"], hook)
