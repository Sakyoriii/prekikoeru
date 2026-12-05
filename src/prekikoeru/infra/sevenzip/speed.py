"""真实写入速度采样：直接读子进程的内核 IO 计数，不依赖 7z 自己的输出。

7-Zip GUI 里显示的速度也是同一个物理量（已写字节 / 时间），只是它算好后画在界面上；
命令行版只吐百分比，所以这里用 GetProcessIoCounters 自己采样。

- 只统计注册进来的 pid，多进程并行解压时求和；
- 每个 pid 以注册时的计数为基线，新进程加入不会造成跳变；
- 进程退出后自动从列表里摘掉；
- 非 Windows 平台一律返回 0，不影响主流程。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import sys
import threading
import time
from collections import deque
from typing import Deque, Dict, Optional, Tuple

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class _IoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


def _kernel32():
    if sys.platform != "win32":
        return None
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wt.HANDLE
        k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        k32.GetProcessIoCounters.argtypes = [wt.HANDLE, ctypes.POINTER(_IoCounters)]
        k32.CloseHandle.argtypes = [wt.HANDLE]
        return k32
    except (OSError, AttributeError):
        return None


_K32 = _kernel32()


def read_write_bytes(pid: int) -> Optional[int]:
    """该进程累计写入字节数；读不到（已退出/无权限）返回 None。"""
    if _K32 is None or pid <= 0:
        return None
    handle = _K32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        counters = _IoCounters()
        if not _K32.GetProcessIoCounters(handle, ctypes.byref(counters)):
            return None
        return int(counters.WriteTransferCount)
    finally:
        _K32.CloseHandle(handle)


class ProcessIoSampler:
    """在后台线程里对一组 pid 采样写盘速度（MB/s）。"""

    def __init__(self, interval: float = 0.4, window: int = 5) -> None:
        self.interval = max(0.1, float(interval))
        self._window = max(1, int(window))
        self._rates: Deque[float] = deque(maxlen=self._window)
        self._baselines: Dict[int, int] = {}
        self._last_written: Dict[int, int] = {}
        self._retired_bytes = 0
        self._generation = 0
        self._total = 0
        self._total_at = 0.0
        self._peak = 0.0
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ---- 生命周期 ----
    def start(self) -> "ProcessIoSampler":
        self._stop.clear()
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(
                target=self._loop, name="io-speed-sampler", daemon=True
            )
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=self.interval * 2 + 0.2)
        self._thread = None

    def __enter__(self) -> "ProcessIoSampler":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    # ---- 供 runner 的 on_spawn / on_exit 回调 ----
    def add(self, pid: int) -> None:
        baseline = read_write_bytes(pid)
        if baseline is None:
            return
        now = time.perf_counter()
        with self._lock:
            self._baselines[pid] = baseline
            self._last_written[pid] = 0
            if self._total_at <= 0:
                self._total_at = now

    def finish(self, pid: int) -> None:
        """子进程退出前收割最终写入量并归入已完成累计，避免并行/短命子进程丢数。"""
        current = read_write_bytes(pid)
        now = time.perf_counter()
        with self._lock:
            base = self._baselines.pop(pid, None)
            if base is None:
                return
            previous = self._last_written.pop(pid, 0)
            observed = max(
                previous,
                max(0, current - base) if current is not None else 0,
            )
            self._retired_bytes += observed
            total = self._retired_bytes + sum(self._last_written.values())
            if self._total_at > 0:
                elapsed = now - self._total_at
                delta = max(0, total - self._total)
                if delta > 0 and elapsed >= max(0.05, self.interval / 4):
                    rate = delta / elapsed / (1024 * 1024)
                    self._rates.append(rate)
                    self._peak = max(self._peak, rate)
                    self._total_at = now
            self._total = max(self._total, total)

    def reset(self) -> None:
        """在密码候选重试之间清零累计字节，避免失败候选污染下一轮进度估算。"""
        with self._lock:
            self._baselines.clear()
            self._last_written.clear()
            self._retired_bytes = 0
            self._generation += 1
            self._total = 0
            self._total_at = 0.0
            self._rates.clear()

    # ---- 读数 ----
    def mbps(self) -> float:
        """最近几次采样的平均值（MB/s）。"""
        with self._lock:
            if not self._rates:
                return 0.0
            return sum(self._rates) / len(self._rates)

    def bytes_per_second(self) -> int:
        return int(self.mbps() * 1024 * 1024)

    def total_bytes(self) -> int:
        with self._lock:
            return self._total

    def peak_mbps(self) -> float:
        with self._lock:
            return self._peak

    # ---- 内部 ----
    def _sample(self) -> None:
        with self._lock:
            baselines = dict(self._baselines)
        if not baselines:
            return
        written: Dict[int, int] = {}
        for pid in baselines:
            current = read_write_bytes(pid)
            if current is None:
                continue
            written[pid] = current

        now = time.perf_counter()
        with self._lock:
            for pid, base in baselines.items():
                if pid not in self._baselines:
                    continue
                if pid in written:
                    live = max(0, written[pid] - base)
                    self._last_written[pid] = max(self._last_written.get(pid, 0), live)
                else:
                    # 进程已退出且未走 finish()：把生前最后观测值归档，绝不倒扣 total
                    self._baselines.pop(pid, None)
                    self._retired_bytes += self._last_written.pop(pid, 0)

            total = self._retired_bytes + sum(self._last_written.values())
            if not written and total <= self._total:
                return
            if self._total_at <= 0:
                self._total, self._total_at = max(self._total, total), now
                return
            elapsed = now - self._total_at
            delta = max(0, total - self._total)
            self._total = max(self._total, total)
            if elapsed <= 0:
                return
            self._total_at = now
            rate = delta / elapsed / (1024 * 1024)
            self._rates.append(rate)
            self._peak = max(self._peak, rate)

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self._sample()
            except (OSError, ValueError):
                continue
