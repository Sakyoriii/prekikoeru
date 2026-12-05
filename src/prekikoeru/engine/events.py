"""进程内事件总线：环形缓冲 + 订阅者队列。

只做三件事：
1. 给每个事件分配递增 seq；
2. 保留最近 capacity 条，供同一个页面内断线后补发；
3. 分发给所有订阅者的 queue，慢消费者不会拖住发布方。
"""

from __future__ import annotations

import queue
import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

# 进度事件可以丢，控制事件不能丢：队列满时优先挤掉最旧的进度
DROPPABLE = {"task.progress"}


def _now() -> str:
    return datetime.now().isoformat(timespec="milliseconds")


@dataclass(frozen=True)
class Event:
    seq: int
    type: str
    at: str
    data: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {"seq": self.seq, "type": self.type, "at": self.at, "data": self.data}

    def to_sse(self) -> str:
        import json

        payload = json.dumps(self.to_dict(), ensure_ascii=False, separators=(",", ":"))
        return f"id: {self.seq}\nevent: {self.type}\ndata: {payload}\n\n"


class EventBus:
    """线程安全的事件扇出器。"""

    def __init__(self, capacity: int = 500) -> None:
        self._capacity = max(1, capacity)
        self._buffer: List[Event] = []
        self._subs: List["queue.Queue[Event]"] = []
        self._lock = threading.Lock()
        self._seq = 0

    # ---- 发布 ----------------------------------------------------------
    def publish(self, type: str, **data: Any) -> Event:
        with self._lock:
            self._seq += 1
            event = Event(seq=self._seq, type=type, at=_now(), data=data)
            self._buffer.append(event)
            if len(self._buffer) > self._capacity:
                del self._buffer[: len(self._buffer) - self._capacity]
            subs = list(self._subs)
        for q in subs:
            self._offer(q, event)
        return event

    def _offer(self, q: "queue.Queue[Event]", event: Event) -> None:
        try:
            q.put_nowait(event)
            return
        except queue.Full:
            pass
        if event.type in DROPPABLE:
            return
        # 控制事件优先：挤掉队首，尽量投递
        try:
            q.get_nowait()
        except queue.Empty:  # pragma: no cover - 竞争下才可能
            return
        try:
            q.put_nowait(event)
        except queue.Full:  # pragma: no cover
            pass

    # ---- 回放与订阅 ----------------------------------------------------
    def since(self, after: int) -> List[Event]:
        with self._lock:
            return [e for e in self._buffer if e.seq > after]

    @property
    def last_seq(self) -> int:
        with self._lock:
            return self._seq

    def subscribe(self, maxsize: int = 512) -> "queue.Queue[Event]":
        q: "queue.Queue[Event]" = queue.Queue(maxsize=maxsize)
        with self._lock:
            self._subs.append(q)
        return q

    def unsubscribe(self, q: "queue.Queue[Event]") -> None:
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subs)


def take(q: "queue.Queue[Event]", timeout: float) -> Optional[Event]:
    try:
        return q.get(timeout=timeout)
    except queue.Empty:
        return None
