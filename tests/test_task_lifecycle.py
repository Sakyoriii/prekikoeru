"""分卷归并、去重与「清空/删除」的回归测试。"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from prekikoeru.app.task_manager import TaskManager
from prekikoeru.core.tasks import Task, TaskStatus, TaskError
from prekikoeru.engine.service import EngineService
from prekikoeru.infra.sqlite.state import TaskStore


def make_manager(tmp_path: Path) -> TaskManager:
    store = TaskStore(tmp_path / "state.db")

    def execute(task: Task, cancel: threading.Event) -> None:  # pragma: no cover
        return None

    return TaskManager(store, execute, skip_processed=False)


def make_volumes(root: Path, count: int = 3) -> list:
    root.mkdir(parents=True, exist_ok=True)
    paths = []
    for index in range(1, count + 1):
        item = root / f"RJ01741028.7z.{index:03d}"
        item.write_bytes(b"x" * 16)
        paths.append(item)
    return paths


def test_retry_rename_only_accepts_no_match(tmp_path):
    store = TaskStore(tmp_path / "state.db")
    calls = []

    def rename(task, rjcode):
        calls.append((task.id, rjcode))
        return None

    manager = TaskManager(
        store, lambda task, cancel: None, skip_processed=False, rename=rename
    )
    ok = Task(source=tmp_path / "RJ1.7z", id="rj-ok")
    ok.status = TaskStatus.NEEDS_ATTENTION
    ok.error = TaskError(code="PK-2003", message="没匹配到作品")
    store.upsert_task(ok)
    other = Task(source=tmp_path / "RJ2.7z", id="rj-other")
    other.status = TaskStatus.NEEDS_ATTENTION
    other.error = TaskError(code="PK-2001", message="网络失败")
    store.upsert_task(other)

    updated = manager.retry_rename("rj-ok", "RJ123456")
    assert updated.status == TaskStatus.DONE
    assert updated.error is None
    assert calls == [("rj-ok", "RJ123456")]

    with pytest.raises(ValueError):
        manager.retry_rename("rj-other", "RJ123456")


def test_set_rj_while_queued_keeps_override(tmp_path):
    store = TaskStore(tmp_path / "state.db")
    manager = TaskManager(store, lambda task, cancel: None, skip_processed=False)
    source = tmp_path / "origin"
    source.write_bytes(b"x")
    task = manager.submit(source)

    updated = manager.set_rj(task.id, "RJ123456")

    assert updated.rj_override == "RJ123456"
    assert store.get_task(task.id).rj_override == "RJ123456"


def test_set_rj_on_no_match_runs_rename(tmp_path):
    store = TaskStore(tmp_path / "state.db")
    calls = []

    def rename(task, rjcode):
        calls.append((task.id, rjcode))
        return None

    manager = TaskManager(
        store, lambda task, cancel: None, skip_processed=False, rename=rename
    )
    output = tmp_path / "out"
    output.mkdir()
    task = Task(source=tmp_path / "origin", id="rj-later", output_root=output)
    task.status = TaskStatus.NEEDS_ATTENTION
    task.error = TaskError(code="PK-2003", message="没匹配到作品", detail=str(output))
    store.upsert_task(task)

    updated = manager.set_rj("rj-later", "RJ123456")

    assert updated.status == TaskStatus.DONE
    assert calls == [("rj-later", "RJ123456")]


def test_submit_same_file_twice_returns_same_task(tmp_path):
    manager = make_manager(tmp_path)
    archive = tmp_path / "RJ00000001.zip"
    archive.write_bytes(b"zip")

    first = manager.submit(archive)
    second = manager.submit(archive)

    assert first.id == second.id
    assert len(manager.store.list_tasks()) == 1


def test_submit_volume_member_folds_to_entry_point(tmp_path):
    manager = make_manager(tmp_path)
    entry, second, third = make_volumes(tmp_path / "vols")

    task_entry = manager.submit(entry)
    task_second = manager.submit(second)
    task_third = manager.submit(third)

    assert task_entry.id == task_second.id == task_third.id
    assert task_entry.source.name == "RJ01741028.7z.001"
    assert len(manager.store.list_tasks()) == 1


def test_submit_after_finish_creates_new_task(tmp_path):
    manager = make_manager(tmp_path)
    archive = tmp_path / "RJ00000002.zip"
    archive.write_bytes(b"zip")

    first = manager.submit(archive)
    first.status = TaskStatus.DONE
    manager.store.upsert_task(first)

    second = manager.submit(archive)
    assert second.id != first.id


def test_discard_removes_finished_rows_only(tmp_path):
    manager = make_manager(tmp_path)
    done_path = tmp_path / "done.zip"
    live_path = tmp_path / "live.zip"
    done_path.write_bytes(b"a")
    live_path.write_bytes(b"b")

    done = manager.submit(done_path)
    done.status = TaskStatus.DONE
    manager.store.upsert_task(done)

    live = manager.submit(live_path)
    live.status = TaskStatus.EXTRACTING
    manager.store.upsert_task(live)

    assert manager.discard([done.id]) == 1
    assert manager.store.get_task(done.id) is None
    # 还在跑的任务不删
    assert manager.discard([live.id]) == 0
    assert manager.store.get_task(live.id) is not None


def test_discard_clears_source_cache(tmp_path):
    manager = make_manager(tmp_path)
    archive = tmp_path / "again.zip"
    archive.write_bytes(b"zip")

    first = manager.submit(archive)
    first.status = TaskStatus.FAILED
    manager.store.upsert_task(first)
    manager.discard([first.id])

    again = manager.submit(archive)
    assert again.id != first.id


def test_clear_tasks_keeps_unfinished(tmp_path):
    pytest.importorskip("fastapi")
    from prekikoeru.engine.service import EngineService

    manager = make_manager(tmp_path)

    class Runtime:
        pass

    runtime = Runtime()
    runtime.manager = manager
    runtime.store = manager.store
    runtime.library = None

    service = EngineService(runtime)

    finished_path = tmp_path / "finished.zip"
    running_path = tmp_path / "running.zip"
    finished_path.write_bytes(b"a")
    running_path.write_bytes(b"b")

    finished = manager.submit(finished_path)
    finished.status = TaskStatus.DONE
    manager.store.upsert_task(finished)

    running = manager.submit(running_path)
    running.status = TaskStatus.EXTRACTING
    manager.store.upsert_task(running)

    with service._lock:
        service._tasks[finished.id] = finished
        service._tasks[running.id] = running

    assert service.clear_tasks() == 1
    assert manager.store.get_task(finished.id) is None
    assert manager.store.get_task(running.id) is not None


def test_skipped_file_is_not_duplicated(tmp_path):
    """已处理过的文件被重复拖入时只留一行「跳过」，不再叠出第二行。"""
    store = TaskStore(tmp_path / "state.db")

    def execute(task: Task, cancel: threading.Event) -> None:  # pragma: no cover
        return None

    manager = TaskManager(store, execute, skip_processed=True)
    archive = tmp_path / "RJ01741028.7z.001"
    archive.write_bytes(b"x" * 16)
    for index in (2, 3):
        (tmp_path / f"RJ01741028.7z.{index:03d}").write_bytes(b"x" * 16)
    stat = archive.stat()
    store.mark_processed(archive, stat.st_size, stat.st_mtime)

    first = manager.submit(archive)
    second = manager.submit(archive)
    third = manager.submit(tmp_path / "RJ01741028.7z.003")

    assert first.status is TaskStatus.SKIPPED
    assert second.id == third.id == first.id
    assert len(store.list_tasks()) == 1


def test_submit_many_folds_volumes_in_one_batch(tmp_path):
    manager = make_manager(tmp_path)
    volumes = make_volumes(tmp_path / "drop", 3)

    tasks = manager.submit_many(list(volumes) + [volumes[0]])

    assert len(tasks) == 1
    assert tasks[0].source.name.endswith(".7z.001")


def _wait_status(store: TaskStore, task_id: str, status: TaskStatus, timeout: float = 3.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        current = store.get_task(task_id)
        if current is not None and current.status is status:
            return
        time.sleep(0.02)
    raise AssertionError(f"task {task_id} did not reach {status}")


def test_discard_force_removes_running_and_does_not_resurrect(tmp_path):
    store = TaskStore(tmp_path / "state.db")

    def slow(task: Task, cancel: threading.Event) -> None:
        time.sleep(0.4)

    manager = TaskManager(store, slow)
    manager.start()
    archive = tmp_path / "running.zip"
    archive.write_bytes(b"x")
    task = manager.submit(archive)
    _wait_status(store, task.id, TaskStatus.PROBING)

    assert manager.discard([task.id], force=True) == 1
    assert store.get_task(task.id) is None

    # worker 结束后不能再把已删除的行 upsert 回来
    time.sleep(0.8)
    assert store.get_task(task.id) is None
    manager.shutdown(wait=False)


def test_discard_queued_then_worker_skips_without_resurrecting(tmp_path):
    store = TaskStore(tmp_path / "state.db")
    manager = TaskManager(store, lambda task, cancel: None)
    archive = tmp_path / "queued.zip"
    archive.write_bytes(b"x")
    task = manager.submit(archive)  # worker 未启动，队列里只有这一项

    assert manager.discard([task.id], force=True) == 1
    assert store.get_task(task.id) is None

    manager.start()
    time.sleep(0.3)
    assert store.get_task(task.id) is None
    manager.shutdown(wait=False)


def test_remove_queued_deletes_db_row(tmp_path):
    store = TaskStore(tmp_path / "state.db")
    manager = TaskManager(store, lambda task, cancel: None)
    archive = tmp_path / "queued2.zip"
    archive.write_bytes(b"x")
    task = manager.submit(archive)

    assert manager.remove_queued([task.id]) == 1
    assert store.get_task(task.id) is None


@pytest.mark.parametrize("status", [TaskStatus.NEEDS_ATTENTION, TaskStatus.INTERRUPTED])
def test_service_remove_stuck_task_uses_force(tmp_path, status):
    store = TaskStore(tmp_path / "state.db")
    manager = TaskManager(store, lambda task, cancel: None)
    archive = tmp_path / f"{status.value}.zip"
    archive.write_bytes(b"x")
    task = manager.submit(archive)
    task.status = status
    task.error = TaskError(code="PK-TEST", message="stuck")
    store.upsert_task(task)

    runtime = SimpleNamespace(manager=manager, store=store, library=None)
    service = EngineService(runtime)
    service._tasks[task.id] = task

    assert service.remove(task.id) == 1
    assert store.get_task(task.id) is None


def test_manager_auto_pauses_when_batch_finishes(tmp_path):
    store = TaskStore(tmp_path / "state.db")
    calls = []

    def execute(task: Task, cancel: threading.Event) -> None:
        calls.append(task.id)

    manager = TaskManager(store, execute)
    manager.start()
    first = manager.submit(tmp_path / "first.zip")
    (tmp_path / "first.zip").write_bytes(b"x")

    deadline = time.time() + 3
    while time.time() < deadline and not (calls and manager.is_paused()):
        time.sleep(0.02)
    assert calls == [first.id]
    assert manager.is_paused()

    second = manager.submit(tmp_path / "second.zip")
    (tmp_path / "second.zip").write_bytes(b"x")
    time.sleep(0.4)
    assert calls == [first.id]  # 暂停后新任务不能自动跑

    manager.resume()
    deadline = time.time() + 3
    while time.time() < deadline and not (len(calls) == 2 and manager.is_paused()):
        time.sleep(0.02)
    assert calls == [first.id, second.id]
    assert manager.is_paused()
    manager.shutdown(wait=False)


def test_cancel_queued_then_retry_executes_once(tmp_path):
    store = TaskStore(tmp_path / "state.db")
    calls = []

    def execute(task: Task, cancel: threading.Event) -> None:
        calls.append(task.id)

    manager = TaskManager(store, execute)
    manager.pause()
    manager.start()
    archive = tmp_path / "cx.zip"
    archive.write_bytes(b"x")
    task = manager.submit(archive)
    time.sleep(0.2)  # worker 已取走旧队列项并等 resume
    assert manager.cancel(task.id)
    assert manager.retry(task.id)
    manager.resume()
    deadline = time.time() + 3
    while time.time() < deadline and not calls:
        time.sleep(0.02)
    time.sleep(0.3)
    assert calls == [task.id]
    manager.shutdown(wait=False)


def test_discard_parent_deletes_children(tmp_path):
    store = TaskStore(tmp_path / "state.db")
    manager = TaskManager(store, lambda task, cancel: None)
    parent = Task(source=tmp_path / "parent.zip", status=TaskStatus.DONE)
    child = Task(
        source=tmp_path / "child.zip",
        parent_id=parent.id,
        status=TaskStatus.DONE,
    )
    for task in (parent, child):
        store.upsert_task(task)

    assert manager.discard([parent.id]) == 2
    assert store.get_task(parent.id) is None
    assert store.get_task(child.id) is None


def test_seed_loads_finished_parent_for_unfinished_child(tmp_path):
    store = TaskStore(tmp_path / "state.db")
    parent = Task(source=tmp_path / "parent.zip", status=TaskStatus.DONE)
    child = Task(
        source=tmp_path / "child.zip",
        parent_id=parent.id,
        status=TaskStatus.NEEDS_PASSWORD,
    )
    child.error = TaskError(code="PK-1102", message="locked")
    store.upsert_task(parent)
    store.upsert_task(child)

    runtime = SimpleNamespace(store=store, manager=None, library=None)
    service = EngineService(runtime)
    assert set(service._tasks) == {parent.id, child.id}
    assert service._tasks[parent.id].status is TaskStatus.DONE
    assert service._tasks[child.id].parent_id == parent.id


def test_parent_not_marked_processed_until_children_done(tmp_path):
    store = TaskStore(tmp_path / "state.db")
    outer = tmp_path / "outer.7z"
    inner = tmp_path / "inner.7z"
    outer.write_bytes(b"outer")
    inner.write_bytes(b"inner")

    allow_inner = {"ok": False}

    def execute(task: Task, cancel: threading.Event) -> None:
        if task.source == outer:
            manager.submit(inner, parent_id=task.id)
            task.status = TaskStatus.DONE
            return
        if not allow_inner["ok"]:
            task.status = TaskStatus.NEEDS_PASSWORD
            task.error = TaskError(code="PK-1102", message="need pw")
            return
        task.status = TaskStatus.DONE

    manager = TaskManager(store, execute, max_workers=1, skip_processed=True)
    manager.start()
    try:
        root_task = manager.submit(outer)
        assert manager.wait_idle(timeout=3)
        # 子包卡在 NEEDS_PASSWORD 时，父包绝不能进 processed
        assert not store.is_processed(outer)

        children = [t for t in store.list_tasks() if t.parent_id == root_task.id]
        assert len(children) == 1
        assert children[0].status is TaskStatus.NEEDS_PASSWORD

        # 补密码重跑子包成功后，父包与子包一并记入 processed
        allow_inner["ok"] = True
        manager.requeue_password_failed(["pw123"])
        assert manager.wait_idle(timeout=3)
        assert store.is_processed(inner)
        assert store.is_processed(outer)
    finally:
        manager.shutdown(wait=False)


def test_shutdown_preserves_actionable_and_parent_chain_across_restart(tmp_path):
    store = TaskStore(tmp_path / "state.db")
    manager = TaskManager(store, lambda task, cancel: None, skip_processed=True)

    done_solo = Task(source=tmp_path / "solo.zip", status=TaskStatus.DONE)
    queued_solo = Task(source=tmp_path / "queued.zip", status=TaskStatus.QUEUED)
    need_rj = Task(source=tmp_path / "norj.zip", status=TaskStatus.NEEDS_ATTENTION)
    need_rj.error = TaskError(code="PK-2003", message="未匹配")
    interrupted = Task(source=tmp_path / "int.zip", status=TaskStatus.INTERRUPTED)
    interrupted.error = TaskError(code="PK-0003", message="中断")
    parent_done = Task(source=tmp_path / "parent.zip", status=TaskStatus.DONE)
    child_pw = Task(
        source=tmp_path / "child.zip",
        parent_id=parent_done.id,
        status=TaskStatus.NEEDS_PASSWORD,
    )
    child_pw.error = TaskError(code="PK-1102", message="缺密码")
    child_done = Task(
        source=tmp_path / "child_ok.zip",
        parent_id=parent_done.id,
        status=TaskStatus.DONE,
    )
    for item in (
        done_solo,
        queued_solo,
        need_rj,
        interrupted,
        parent_done,
        child_pw,
        child_done,
    ):
        store.upsert_task(item)

    runtime = SimpleNamespace(manager=manager, store=store, library=None)
    service = EngineService(runtime)
    service.clear_tasks(all_tasks=True, preserve_actionable=True)

    remaining = {task.id for task in store.list_tasks()}
    assert remaining == {need_rj.id, interrupted.id, parent_done.id, child_pw.id}

    # 模拟重开窗口：_seed 应恢复三类未完成任务 + 子任务所需的已完成父任务
    restarted_manager = TaskManager(store, lambda task, cancel: None, skip_processed=True)
    restarted_service = EngineService(
        SimpleNamespace(manager=restarted_manager, store=store, library=None)
    )
    assert set(restarted_service._tasks) == {
        need_rj.id,
        interrupted.id,
        parent_done.id,
        child_pw.id,
    }


def test_queued_task_reports_real_disk_size_including_volumes(tmp_path):
    from prekikoeru.engine.serialize import task_dict

    manager = make_manager(tmp_path)
    vol_dir = tmp_path / "split"
    vol_dir.mkdir()
    parts = []
    for idx in range(1, 6):
        p = vol_dir / f"114514.z.{idx:03d}"
        p.write_bytes((b"PK\x03\x04" if idx == 1 else b"\x00\x00\x00\x00") + b"a" * 96)
        parts.append(p)
    last = vol_dir / "114514.z i p.006"
    last.write_bytes(b"b" * 40)
    parts.append(last)

    tasks = manager.submit_many(parts)
    assert len(tasks) == 1
    task = tasks[0]
    assert task.source.name == "114514.z.001"
    expected_bytes = 5 * 100 + 40
    assert task.source_size == expected_bytes
    assert task_dict(task)["sizeBytes"] == expected_bytes

    # 持久化到 state.db 后重新读取仍保留真实大小
    reloaded = manager.store.get_task(task.id)
    assert reloaded is not None
    assert reloaded.source_size == expected_bytes
    assert task_dict(reloaded)["sizeBytes"] == expected_bytes


def test_retry_parent_retries_all_failed_and_unfinished_children_preserving_merge_into(tmp_path):
    store = TaskStore(tmp_path / "state.db")
    ran = []

    def execute(task: Task, cancel: threading.Event) -> None:
        ran.append((task.id, task.merge_into))
        task.status = TaskStatus.DONE

    manager = TaskManager(store, execute, max_workers=1, skip_processed=False)

    parent_src = tmp_path / "outer.zip"
    parent_src.write_bytes(b"outer")
    out_dir = tmp_path / "out_outer"
    out_dir.mkdir()
    c_done_src = out_dir / "c_done.zip"
    c_fail1_src = out_dir / "c_fail1.zip"
    c_fail2_src = out_dir / "c_fail2.zip"
    gc_fail_src = out_dir / "gc_fail.zip"
    for p in (c_done_src, c_fail1_src, c_fail2_src, gc_fail_src):
        p.write_bytes(b"child")

    parent = Task(source=parent_src, id="p1", status=TaskStatus.DONE, output_root=out_dir)
    c_done = Task(source=c_done_src, id="c_done", parent_id="p1", status=TaskStatus.DONE, output_root=out_dir)
    c_fail1 = Task(source=c_fail1_src, id="c_fail1", parent_id="p1", status=TaskStatus.FAILED, merge_into=out_dir)
    c_fail2 = Task(source=c_fail2_src, id="c_fail2", parent_id="p1", status=TaskStatus.SKIPPED, merge_into=out_dir)
    gc_fail = Task(source=gc_fail_src, id="gc_fail", parent_id="c_done", status=TaskStatus.INTERRUPTED, merge_into=out_dir)

    for item in (parent, c_done, c_fail1, c_fail2, gc_fail):
        store.upsert_task(item)

    manager.start()
    try:
        assert manager.retry("p1")
        assert manager.wait_idle(timeout=3)
    finally:
        manager.shutdown(wait=False)

    ran_ids = [tid for tid, _ in ran]
    assert set(ran_ids) == {"c_fail1", "c_fail2", "gc_fail"}
    assert "p1" not in ran_ids
    assert "c_done" not in ran_ids
    # 每个子包重试后都保留了 merge_into
    for _, merge_into in ran:
        assert merge_into == out_dir
    for tid in ("c_fail1", "c_fail2", "gc_fail"):
        assert store.get_task(tid).status is TaskStatus.DONE


def test_retry_parent_falls_back_to_parent_when_children_deleted(tmp_path):
    store = TaskStore(tmp_path / "state.db")
    ran = []

    def execute(task: Task, cancel: threading.Event) -> None:
        ran.append(task.id)
        task.status = TaskStatus.DONE

    manager = TaskManager(store, execute, max_workers=1, skip_processed=False)
    parent_src = tmp_path / "outer.zip"
    parent_src.write_bytes(b"outer")
    parent = Task(source=parent_src, id="p1", status=TaskStatus.DONE)
    missing_child = Task(
        source=tmp_path / "deleted_dir" / "child.zip",
        id="c1",
        parent_id="p1",
        status=TaskStatus.FAILED,
    )
    store.upsert_task(parent)
    store.upsert_task(missing_child)

    manager.start()
    try:
        assert manager.retry("p1")
        assert manager.wait_idle(timeout=3)
    finally:
        manager.shutdown(wait=False)

    assert ran == ["p1"]


def test_session_returns_idle_after_batch_auto_pause_and_manual_pause_drain(tmp_path):
    store = TaskStore(tmp_path / "state.db")
    gate = threading.Event()
    started = threading.Event()

    def execute(task: Task, cancel: threading.Event) -> None:
        started.set()
        gate.wait(timeout=3)
        task.status = TaskStatus.DONE

    manager = TaskManager(store, execute, max_workers=1, skip_processed=False)
    runtime = SimpleNamespace(manager=manager, store=store, library=None, limiter=None)
    service = EngineService(runtime).attach()

    first = tmp_path / "first.zip"
    first.write_bytes(b"x")
    service.add_tasks([str(first)])
    assert service.session()["state"] == "idle"

    service.start()
    assert started.wait(timeout=3)
    assert service.session()["state"] == "running"

    # 柔和暂停：在最后一个任务仍在跑时进入 paused，任务一结束即回到 idle
    service.pause()
    assert service.session()["state"] == "paused"
    gate.set()

    deadline = time.time() + 3
    while time.time() < deadline and service.session()["state"] != "idle":
        time.sleep(0.02)
    assert service.session()["state"] == "idle"
    assert manager.is_auto_paused()
    manager.shutdown(wait=False)


def test_retry_all_requeues_stopped_failed_and_password_tasks_only(tmp_path):
    store = TaskStore(tmp_path / "state.db")
    ran = []

    def execute(task: Task, cancel: threading.Event) -> None:
        ran.append((task.id, task.merge_into))
        task.status = TaskStatus.DONE

    manager = TaskManager(store, execute, max_workers=1, skip_processed=False)
    out_dir = tmp_path / "parent_out"
    out_dir.mkdir()

    def make_file(name: str) -> Path:
        p = tmp_path / name
        p.write_bytes(b"payload")
        return p

    t_done = Task(source=make_file("done.zip"), id="t_done", status=TaskStatus.DONE)
    t_hist = Task(
        source=make_file("hist.zip"),
        id="t_hist",
        status=TaskStatus.SKIPPED,
        error=TaskError(code="PK-0001", message="已处理过"),
    )
    t_rj = Task(
        source=make_file("norj.zip"),
        id="t_rj",
        status=TaskStatus.NEEDS_ATTENTION,
        error=TaskError(code="PK-2003", message="未匹配"),
    )
    t_fail = Task(source=make_file("fail.zip"), id="t_fail", status=TaskStatus.FAILED)
    t_int = Task(
        source=make_file("int.zip"),
        id="t_int",
        status=TaskStatus.INTERRUPTED,
        error=TaskError(code="PK-0003", message="中断"),
    )
    t_cancel = Task(source=make_file("cancel.zip"), id="t_cancel", status=TaskStatus.CANCELLED)
    t_skip = Task(
        source=make_file("skip.zip"),
        id="t_skip",
        status=TaskStatus.SKIPPED,
        error=TaskError(code="PK-0002", message="用户跳过"),
    )
    t_pw = Task(
        source=make_file("pw.zip"),
        id="t_pw",
        status=TaskStatus.NEEDS_PASSWORD,
        error=TaskError(code="PK-1102", message="缺密码"),
    )
    t_net = Task(
        source=make_file("net.zip"),
        id="t_net",
        status=TaskStatus.NEEDS_ATTENTION,
        error=TaskError(code="PK-2001", message="网络失败"),
    )
    t_parent = Task(
        source=make_file("parent.zip"),
        id="t_parent",
        status=TaskStatus.DONE,
        output_root=out_dir,
    )
    c_pw_src = out_dir / "child_pw.zip"
    c_pw_src.write_bytes(b"child")
    t_child_pw = Task(
        source=c_pw_src,
        id="t_child_pw",
        parent_id="t_parent",
        status=TaskStatus.NEEDS_PASSWORD,
        merge_into=out_dir,
    )
    for item in (
        t_done,
        t_hist,
        t_rj,
        t_fail,
        t_int,
        t_cancel,
        t_skip,
        t_pw,
        t_net,
        t_parent,
        t_child_pw,
    ):
        store.upsert_task(item)

    manager.start()
    try:
        requeued = manager.retry_all()
        assert {t.id for t in requeued} == {
            "t_fail",
            "t_int",
            "t_cancel",
            "t_skip",
            "t_pw",
            "t_net",
            "t_child_pw",
        }
        assert manager.wait_idle(timeout=3)
    finally:
        manager.shutdown(wait=False)

    ran_map = dict(ran)
    assert set(ran_map) == {
        "t_fail",
        "t_int",
        "t_cancel",
        "t_skip",
        "t_pw",
        "t_net",
        "t_child_pw",
    }
    assert ran_map["t_child_pw"] == out_dir
    assert store.get_task("t_done").status is TaskStatus.DONE
    assert store.get_task("t_hist").status is TaskStatus.SKIPPED
    assert store.get_task("t_rj").status is TaskStatus.NEEDS_ATTENTION


