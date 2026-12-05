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

    # ---- 供 runner 的 on_spawn 回调 ----
    def add(self, pid: int) -> None:
        baseline = read_write_bytes(pid)
        if baseline is None:
            return
        with self._lock:
            self._baselines[pid] = baseline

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
        if _K32 is None:
            return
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
        if not written:
            with self._lock:
                self._baselines.clear()
            return

        total = sum(written[pid] - baselines[pid] for pid in written)
        now = time.monotonic()
        with self._lock:
            for dead in [p for p in self._baselines if p not in written]:
                self._baselines.pop(dead, None)
            if self._total_at <= 0:
                self._total, self._total_at = total, now
                return
            elapsed = now - self._total_at
            if elapsed <= 0:
                return
            delta = max(0, total - self._total)
            self._total, self._total_at = total, now
            rate = delta / elapsed / (1024 * 1024)
            self._rates.append(rate)
            self._peak = max(self._peak, rate)

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self._sample()
            except (OSError, ValueError):
                continue
