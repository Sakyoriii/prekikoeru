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

    def test_exited_child_bytes_are_retained_without_drop(self):
        from unittest import mock

        values = {101: 0, 102: 0}

        def fake_read(pid: int):
            return values.get(pid)

        with mock.patch("prekikoeru.infra.sevenzip.speed.read_write_bytes", side_effect=fake_read):
            sampler = ProcessIoSampler(interval=0.1, window=2)
            sampler.add(101)
            sampler.add(102)
            values[101] = 10 << 20
            values[102] = 4 << 20
            sampler._sample()
            self.assertEqual(sampler.total_bytes(), 14 << 20)

            # 101 退出消失，102 继续写 8MB：总字节应升到 22MB，速度不能归零
            time.sleep(0.03)
            values.pop(101)
            values[102] = 12 << 20
            sampler._sample()
            self.assertEqual(sampler.total_bytes(), 22 << 20)
            self.assertGreater(sampler.mbps(), 0.0)

    def test_finish_harvests_short_lived_process(self):
        from unittest import mock

        values = {202: 1 << 20}
        with mock.patch("prekikoeru.infra.sevenzip.speed.read_write_bytes", side_effect=values.get):
            sampler = ProcessIoSampler(interval=0.2)
            sampler.add(202)
            time.sleep(0.06)
            values[202] = 9 << 20
            sampler.finish(202)
            self.assertEqual(sampler.total_bytes(), 8 << 20)
            self.assertGreater(sampler.mbps(), 0.0)

    @unittest.skipUnless(WINDOWS, "GetProcessIoCounters 只在 Windows 上有")
    def test_runner_harvests_exit_bytes_through_bound_and_explicit_hooks(self):
        from prekikoeru.infra.sevenzip.runner import SubprocessRunner

        # Windows venv 的 Scripts/python.exe 是转发壳，自身不做文件/管道写；取真实解释器验证内核 IO 收割
        exe = getattr(sys, "_base_executable", sys.executable)
        payload = 4 << 20
        code = f"import sys; sys.stdout.buffer.write(bytes({payload}))"

        # 1) 仅传 sampler.add 绑定方法（兜底走 __self__.finish）
        sampler_bound = ProcessIoSampler(interval=0.5)
        SubprocessRunner().run([exe, "-c", code], on_spawn=sampler_bound.add)
        self.assertGreaterEqual(sampler_bound.total_bytes(), payload)

        # 2) 显式传 on_exit=sampler.finish
        sampler_explicit = ProcessIoSampler(interval=0.5)
        SubprocessRunner().run(
            [exe, "-c", code],
            on_spawn=sampler_explicit.add,
            on_exit=sampler_explicit.finish,
        )
        self.assertGreaterEqual(sampler_explicit.total_bytes(), payload)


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
