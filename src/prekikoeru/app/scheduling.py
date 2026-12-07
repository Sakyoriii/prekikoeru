"""全局解压许可（M）与分类解压门（MT/ST/IO）。

原则：固定上限、可取消等待、finally 释放；不做运行中动态缩容。
锁顺序固定为 **gate → limiter**，不允许反过来。
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Callable, Iterator, Optional

from prekikoeru.infra.sevenzip.errors import PK_CANCELLED, SevenZipCancelled


def _cancel_requested(cancel: Optional[threading.Event]) -> bool:
    return cancel is not None and cancel.is_set()


def _cancelled(message: str) -> SevenZipCancelled:
    return SevenZipCancelled(PK_CANCELLED, message)


class GlobalExtractionLimiter:
    """全局 7z 并发上限：任何时刻 active <= limit。

    只包住 `SevenZip.extract()`；`7z l` 探测不进这个许可。
    """

    def __init__(self, limit: int):
        self._limit = max(1, int(limit))
        self._condition = threading.Condition()
        self._active = 0
        self._waiters = 0
        self._closed = False

    @property
    def limit(self) -> int:
        return self._limit

    @property
    def active(self) -> int:
        with self._condition:
            return self._active

    @property
    def waiters(self) -> int:
        with self._condition:
            return self._waiters

    def stats(self) -> dict:
        with self._condition:
            return {
                "limit": self._limit,
                "active": self._active,
                "waiters": self._waiters,
            }

    def acquire(self, cancel: Optional[threading.Event] = None) -> None:
        with self._condition:
            if self._closed:
                raise _cancelled("全局解压许可已关闭")
            if _cancel_requested(cancel):
                raise _cancelled("等待解压许可已取消")
            self._waiters += 1
            try:
                while self._active >= self._limit:
                    if self._closed:
                        raise _cancelled("全局解压许可已关闭")
                    if _cancel_requested(cancel):
                        raise _cancelled("等待解压许可已取消")
                    self._condition.wait(0.1)
                if self._closed:
                    raise _cancelled("全局解压许可已关闭")
                if _cancel_requested(cancel):
                    raise _cancelled("等待解压许可已取消")
                self._active += 1
            finally:
                self._waiters -= 1

    def release(self) -> None:
        with self._condition:
            if self._active > 0:
                self._active -= 1
            self._condition.notify()

    @contextmanager
    def slot(self, cancel: Optional[threading.Event] = None) -> Iterator[None]:
        self.acquire(cancel)
        try:
            yield
        finally:
            self.release()

    def close(self) -> None:
        """关闭后拒绝新许可，并唤醒所有等待者（它们会抛取消）。"""
        with self._condition:
            self._closed = True
            self._condition.notify_all()


class ExtractionGate:
    """按包分类的解压门：MT 独占，ST/IO 按各自上限共享。

    - MT 等待时阻止新的 ST/IO 进入（writer preference），避免 ST 长批把 MT 饿死。
    - 共享名额按类分别计数：ST 最多 st_limit，IO 最多 io_limit。
    - 等待可被 cancel 打断；关闭时唤醒所有 waiter。
    """

    def __init__(self, *, st_limit: int = 2, io_limit: int = 2):
        self._st_limit = max(1, int(st_limit))
        self._io_limit = max(1, int(io_limit))
        self._condition = threading.Condition()
        self._st_active = 0
        self._io_active = 0
        self._mt_active = False
        self._mt_waiting = 0
        self._waiters = 0
        self._closed = False

    @property
    def st_limit(self) -> int:
        return self._st_limit

    @property
    def io_limit(self) -> int:
        return self._io_limit

    def stats(self) -> dict:
        with self._condition:
            return {
                "stLimit": self._st_limit,
                "ioLimit": self._io_limit,
                "stActive": self._st_active,
                "ioActive": self._io_active,
                "mtActive": 1 if self._mt_active else 0,
                "waiters": self._waiters,
            }

    def _can_enter(self, mode: str) -> bool:
        if self._closed:
            return False
        if mode == "mt":
            return not self._mt_active and self._st_active == 0 and self._io_active == 0
        if self._mt_active or self._mt_waiting:
            return False
        if mode == "st":
            return self._st_active < self._st_limit
        if mode == "io":
            return self._io_active < self._io_limit
        raise ValueError(f"未知解压模式：{mode}")

    def _enter(self, mode: str) -> None:
        if mode == "mt":
            self._mt_active = True
        elif mode == "st":
            self._st_active += 1
        elif mode == "io":
            self._io_active += 1

    def _leave(self, mode: str) -> None:
        if mode == "mt":
            self._mt_active = False
        elif mode == "st" and self._st_active > 0:
            self._st_active -= 1
        elif mode == "io" and self._io_active > 0:
            self._io_active -= 1
        self._condition.notify_all()

    def acquire(
        self,
        mode: str,
        cancel: Optional[threading.Event] = None,
        *,
        on_wait: Optional[Callable[[bool], None]] = None,
    ) -> None:
        if mode not in {"mt", "st", "io"}:
            raise ValueError(f"未知解压模式：{mode}")
        waited = False
        with self._condition:
            if self._closed:
                raise _cancelled("解压门已关闭")
            if _cancel_requested(cancel):
                raise _cancelled("等待解压门已取消")
            if mode == "mt":
                self._mt_waiting += 1
            self._waiters += 1
            try:
                while not self._can_enter(mode):
                    if not waited:
                        waited = True
                        if on_wait is not None:
                            on_wait(True)
                    if self._closed:
                        raise _cancelled("解压门已关闭")
                    if _cancel_requested(cancel):
                        raise _cancelled("等待解压门已取消")
                    self._condition.wait(0.1)
                if self._closed:
                    raise _cancelled("解压门已关闭")
                if _cancel_requested(cancel):
                    raise _cancelled("等待解压门已取消")
                self._enter(mode)
            finally:
                if mode == "mt":
                    self._mt_waiting -= 1
                self._waiters -= 1
                self._condition.notify_all()
                if waited and on_wait is not None:
                    on_wait(False)

    def release(self, mode: str) -> None:
        with self._condition:
            self._leave(mode)

    @contextmanager
    def hold(
        self,
        mode: str,
        cancel: Optional[threading.Event] = None,
        *,
        on_wait: Optional[Callable[[bool], None]] = None,
    ) -> Iterator[None]:
        self.acquire(mode, cancel, on_wait=on_wait)
        try:
            yield
        finally:
            self.release(mode)

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._condition.notify_all()
