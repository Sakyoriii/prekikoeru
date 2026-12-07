from __future__ import annotations

import queue
import time
from pathlib import Path
from types import SimpleNamespace

from prekikoeru.app.task_manager import TaskEvent
from prekikoeru.core.config import AppConfig
from prekikoeru.core.tasks import Stage, Task, TaskError, TaskStatus
from prekikoeru.engine.events import EventBus
from prekikoeru.engine.serialize import counts_of, task_dict
from prekikoeru.engine.service import EngineService


class _Store:
    def list_tasks(self):
        return []


def _runtime() -> SimpleNamespace:
    return SimpleNamespace(
        store=_Store(),
        config=AppConfig(),
        manager=None,
        paths=SimpleNamespace(log=None),
    )


# ---- EventBus ---------------------------------------------------------
def test_seq_is_monotonic_and_replayable():
    bus = EventBus(capacity=10)
    first = bus.publish("task.added", task={"id": "a"})
    second = bus.publish("task.updated", task={"id": "a"})
    assert (first.seq, second.seq) == (1, 2)
    assert [e.seq for e in bus.since(1)] == [2]
    assert bus.last_seq == 2


def test_buffer_trims_to_capacity():
    bus = EventBus(capacity=3)
    for index in range(5):
        bus.publish("log", text=str(index))
    kept = bus.since(0)
    assert [e.data["text"] for e in kept] == ["2", "3", "4"]


def test_subscriber_receives_and_unsubscribes():
    bus = EventBus()
    q = bus.subscribe()
    bus.publish("session", session={"state": "idle"})
    event = q.get_nowait()
    assert event.type == "session"
    bus.unsubscribe(q)
    bus.publish("session", session={"state": "running"})
    assert q.empty()


def test_progress_is_dropped_when_queue_is_full_but_control_passes():
    bus = EventBus()
    q = bus.subscribe(maxsize=1)
    bus.publish("task.progress", task={"id": "a"})
    bus.publish("task.progress", task={"id": "a"})  # 满，丢弃
    bus.publish("task.updated", task={"id": "a"})  # 控制事件挤掉最旧的
    first = q.get_nowait()
    assert first.type == "task.updated"


# ---- serialize --------------------------------------------------------
def test_task_dict_shape():
    task = Task(
        source=Path("H:/a/RJ01073321_test.zip"),
        name="RJ01073321_test.zip",
        status=TaskStatus.FAILED,
        stage=Stage.EXTRACT,
        progress=0.42,
        speed_bps=1024 * 1024,
    )
    task.error = TaskError(code="PK-4002", message="CRC 校验失败", stage=Stage.EXTRACT)
    payload = task_dict(task)
    assert payload["rj"] == "RJ01073321"
    assert payload["state"] == "failed"
    assert payload["stage"] == "extract"
    assert payload["progress"] == 42.0
    assert payload["speedBps"] == 1024 * 1024
    assert payload["error"]["code"] == "PK-4002"


def test_counts_rollup_parent_and_children():
    parent = Task(source=Path("a.zip"), status=TaskStatus.EXTRACTING)
    child = Task(source=Path("b.zip"), parent_id=parent.id, status=TaskStatus.FAILED)
    counts = counts_of([parent, child])
    assert counts["total"] == 1
    assert counts["failed"] == 1
    assert counts["running"] == 0


# ---- EngineService ----------------------------------------------------
def test_service_maps_state_events_and_throttles_progress():
    service = EngineService(_runtime())
    task = Task(source=Path("a.zip"), name="RJ01000001_a.zip")
    service.handle_event(TaskEvent(kind="queued", task=task))
    kinds = [e.type for e in service.bus.since(0)]
    assert kinds[:2] == ["task.added", "task.updated"]

    before = service.bus.last_seq
    service.handle_event(TaskEvent(kind="progress", task=task))
    service.handle_event(TaskEvent(kind="progress", task=task))
    assert service.bus.last_seq == before + 1  # 第二次被 10Hz 节流

    time.sleep(0.11)
    service.handle_event(TaskEvent(kind="progress", task=task))
    assert service.bus.last_seq == before + 2


def test_service_progress_bypasses_throttle_on_phase_change_or_force():
    service = EngineService(_runtime())
    task = Task(
        source=Path("a.zip"),
        name="RJ01000003_a.zip",
        status=TaskStatus.PROBING,
        stage=Stage.PROBE,
        progress=0.01,
    )
    service.handle_event(TaskEvent(kind="progress", task=task))
    seq_after_probe = service.bus.last_seq

    # 紧接着在 100ms 内切换到 EXTRACT (3%)：必须绕过节流立即推送，不让 UI 停在 1%
    task.status = TaskStatus.EXTRACTING
    task.stage = Stage.EXTRACT
    task.progress = 0.03
    service.handle_event(TaskEvent(kind="progress", task=task))
    assert service.bus.last_seq == seq_after_probe + 1

    # 同阶段内 force=True（例如「等待并发槽」提示）也必须立即推送
    task.current_file = "等待并发槽"
    service.handle_event(TaskEvent(kind="progress", task=task, data={"force": True}))
    assert service.bus.last_seq == seq_after_probe + 2

    # 同阶段内无 force 的连续普通进度依然被 100ms 节流
    service.handle_event(TaskEvent(kind="progress", task=task))
    assert service.bus.last_seq == seq_after_probe + 2


def test_snapshot_contains_state_and_settings():
    service = EngineService(_runtime())
    task = Task(source=Path("a.zip"), name="RJ01000002_b.zip")
    service.handle_event(TaskEvent(kind="queued", task=task))
    snap = service.snapshot()
    assert snap["counts"]["total"] == 1
    assert snap["tasks"][0]["rj"] == "RJ01000002"
    assert snap["settings"]["parallel"] == 6
    assert snap["seq"] == service.bus.last_seq


def test_slow_subscriber_does_not_block_publisher():
    service = EngineService(_runtime())
    q = service.bus.subscribe(maxsize=2)
    start = time.monotonic()
    for index in range(200):
        service.handle_event(
            TaskEvent(kind="progress", task=Task(source=Path("a.zip"), progress=index / 200))
        )
    assert time.monotonic() - start < 2.0
    assert q.qsize() <= 2
    assert isinstance(q, queue.Queue)
