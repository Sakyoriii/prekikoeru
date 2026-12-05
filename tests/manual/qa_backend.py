"""v2 对照 v1/原版的针对性回归探针（只读项目代码，不改）。

在 workspace 的临时目录里跑，结果只打印，不写项目文件。
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(r"H:\dsh_workspace\prekikoeru-next-v2")
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.runtime import Runtime  # noqa: E402
from prekikoeru.app.task_manager import TaskManager  # noqa: E402
from prekikoeru.core.config import validate_config  # noqa: E402
from prekikoeru.core.tasks import Task, TaskStatus  # noqa: E402
from prekikoeru.engine.service import EngineService  # noqa: E402
from prekikoeru.infra.sqlite.state import TaskStore  # noqa: E402

BASE = Path(r"H:\dsh_workspace\prekikoeru-next-v2\tests\manual\run")
RESULTS = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(("PASS " if ok else "FAIL ") + name + ("  | " + detail if detail else ""))


def fresh(name: str) -> Path:
    path = BASE / name
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True)
    return path


def make_manager(root: Path, executor=None, *, skip_processed: bool = False):
    store = TaskStore(root / "state.db")
    calls = []
    lock = threading.Lock()

    def execute(task: Task, cancel: threading.Event) -> None:
        with lock:
            calls.append(task.source.name)
        if executor is not None:
            executor(task, cancel)

    manager = TaskManager(store, execute, skip_processed=skip_processed)
    manager.calls = calls
    return manager, store


# ---------------------------------------------------------------------------
# 1. force=True 对“已处理过”的跳过行无效
# ---------------------------------------------------------------------------
def probe_force_skipped():
    root = fresh("force")
    manager, store = make_manager(root, skip_processed=True)
    archive = root / "RJ01000001.zip"
    archive.write_bytes(b"zip")
    stat = archive.stat()
    store.mark_processed(archive, stat.st_size, stat.st_mtime)

    first = manager.submit(archive)
    again = manager.submit(archive, force=True)
    check(
        "submit(force=True) 能绕过已处理跳过",
        again.status is TaskStatus.QUEUED and again.id != first.id,
        f"first={first.status.value}, force_ret={again.status.value}, same_id={again.id == first.id}",
    )


# ---------------------------------------------------------------------------
# 2. 保存设置后 output_root 是否跟随（Qt v1 的 _apply_config 会更新）
# ---------------------------------------------------------------------------
def probe_output_root():
    root = fresh("output_root")
    runtime = Runtime.create(root=root, need_sevenzip=True, detect_interrupted=False)
    service = EngineService(runtime)
    before = runtime.pipeline.output_root
    target = root / "new-output"
    service.save_settings({"output": str(target)})
    after = runtime.pipeline.output_root
    check(
        "保存 output 后 Pipeline.output_root 热更新",
        after == target,
        f"before={before}, after={after}, runtime.output_dir={runtime.output_dir}",
    )
    check(
        "保存 output 后 snapshot.output 与实际落点一致",
        Path(service.snapshot()["output"]) == after,
        f"snapshot={service.snapshot()['output']}, pipeline={after}",
    )
    runtime.close()


# ---------------------------------------------------------------------------
# 3. 保存设置是否跑 validate_config / 拒绝不可写、空、指向文件的 output
# ---------------------------------------------------------------------------
def probe_settings_validation():
    root = fresh("settings_validation")
    runtime = Runtime.create(root=root, need_sevenzip=True, detect_interrupted=False)
    service = EngineService(runtime)

    # 3a. 模板缺 {rjcode}：validate_config 会拒绝，引擎应 400
    try:
        service.save_settings({"template": "{work_name}"})
        accepted = True
    except Exception as err:  # noqa: BLE001
        accepted = False
        print("      template rejected:", err)
    check(
        "PUT settings 校验模板必须含 {rjcode}",
        not accepted,
        f"accepted={accepted}, current={runtime.config.renaming.template!r}",
    )

    # 3b. 空 output
    try:
        service.save_settings({"output": ""})
        empty_accepted = True
    except Exception:  # noqa: BLE001
        empty_accepted = False
    check(
        "PUT settings 拒绝空 output",
        not empty_accepted,
        f"accepted={empty_accepted}, output={runtime.config.paths.output!r}",
    )
    if empty_accepted:
        print("      pipeline.output_root =", runtime.pipeline.output_root)

    # 3c. output 指向一个普通文件下的子路径（必然不可写/不是目录）
    blocker = root / "iam-a-file"
    blocker.write_text("x", encoding="utf-8")
    bad_output = blocker / "out"
    try:
        service.save_settings({"output": str(bad_output)})
        bad_accepted = True
    except Exception:  # noqa: BLE001
        bad_accepted = False
    check(
        "PUT settings 拒绝不可写的 output",
        not bad_accepted,
        f"accepted={bad_accepted}, output={runtime.config.paths.output}",
    )
    print("      validate_config errors now:", validate_config(runtime.config))
    runtime.close()


# ---------------------------------------------------------------------------
# 4. 删除排队中的任务：state.db 是否清掉
# ---------------------------------------------------------------------------
def probe_delete_queued():
    root = fresh("delete_queued")
    manager, store = make_manager(root)
    archive = root / "queued.zip"
    archive.write_bytes(b"zip")
    task = manager.submit(archive)

    class Runtime:
        pass

    runtime = Runtime()
    runtime.manager = manager
    runtime.store = store
    runtime.library = None
    service = EngineService(runtime)
    service._tasks[task.id] = task

    removed = service.remove(task.id)
    still = store.get_task(task.id)
    check(
        "删除排队任务后 state.db 不留行",
        removed == 1 and still is None,
        f"removed={removed}, db_status={still.status.value if still else None}",
    )
    if still is not None:
        manager.store.mark_interrupted()
        ghost = store.list_tasks(TaskStatus.INTERRUPTED)
        check(
            "重启不会把已删排队任务当 INTERRUPTED 恢复",
            not ghost,
            f"interrupted={[t.id for t in ghost]}",
        )


# ---------------------------------------------------------------------------
# 5. 运行中 clear(all_tasks=True) 后，worker 结束会把行重新 upsert 回来
# ---------------------------------------------------------------------------
def probe_clear_running():
    root = fresh("clear_running")

    def slow(task, cancel):
        time.sleep(0.5)

    manager, store = make_manager(root, slow)
    archive = root / "running.zip"
    archive.write_bytes(b"zip")

    class Runtime:
        pass

    runtime = Runtime()
    runtime.manager = manager
    runtime.store = store
    runtime.library = None
    service = EngineService(runtime)

    service.start()
    task = service.add_tasks([str(archive)])["ids"][0]
    deadline = time.time() + 3
    while time.time() < deadline:
        row = store.get_task(task)
        if row is not None and row.status is TaskStatus.PROBING:
            break
        time.sleep(0.02)

    removed = service.clear_tasks(all_tasks=True)
    right_after = store.get_task(task)
    time.sleep(0.9)
    resurrected = store.get_task(task)
    check(
        "清空（含运行中）后 DB 行不会复活",
        right_after is None and resurrected is None,
        f"removed={removed}, right_after={right_after is not None}, resurrected={resurrected is not None}",
    )
    manager.shutdown(wait=False)


# ---------------------------------------------------------------------------
# 6. 批次结束后引擎不自动暂停：新入队任务会立刻开跑
# ---------------------------------------------------------------------------
def probe_auto_pause():
    root = fresh("auto_pause")
    manager, store = make_manager(root)
    first = root / "first.zip"
    second = root / "second.zip"
    first.write_bytes(b"a")
    second.write_bytes(b"b")

    manager.start()
    manager.submit(first)
    deadline = time.time() + 3
    while time.time() < deadline and not (manager.calls == ["first.zip"] and manager.is_paused()):
        time.sleep(0.02)
    idle = manager.is_idle()
    paused_after_batch = manager.is_paused()

    manager.submit(second)
    time.sleep(0.6)
    auto_ran = "second.zip" in manager.calls
    check(
        "批次完成后自动暂停（新任务须点开始）",
        paused_after_batch and not auto_ran,
        f"idle={idle}, paused={paused_after_batch}, auto_ran={auto_ran}, calls={manager.calls}",
    )
    manager.shutdown(wait=False)


# ---------------------------------------------------------------------------
# 7. 网络设置是否热应用（Qt v1 会重建 MetadataService 的 client）
# ---------------------------------------------------------------------------
def probe_metadata_hot_apply():
    root = fresh("metadata_hot")
    runtime = Runtime.create(root=root, need_sevenzip=False, detect_interrupted=False)
    service = EngineService(runtime)
    old_proxy = runtime.metadata.client.transport.proxy
    old_timeout = runtime.metadata.client.transport.connect_timeout
    service.save_settings({"proxy": "http://127.0.0.1:9999", "connectTimeout": 3})
    new_proxy = runtime.metadata.client.transport.proxy
    new_timeout = runtime.metadata.client.transport.connect_timeout
    check(
        "保存 proxy/timeout 后 MetadataService 立即使用新值",
        new_proxy == "http://127.0.0.1:9999" and new_timeout == 3,
        f"transport=({old_proxy},{old_timeout}) -> ({new_proxy},{new_timeout}), config=({runtime.config.metadata.proxy},{runtime.config.metadata.connect_timeout})",
    )
    runtime.close()


# ---------------------------------------------------------------------------
# 8. 设置里的 afterExtract 是否真的会被消费
# ---------------------------------------------------------------------------
def probe_after_extract():
    src = (ROOT / "src" / "prekikoeru").rglob("*.py")
    hits = []
    for path in src:
        text = path.read_text(encoding="utf-8", errors="replace")
        if "after_extract" in text:
            hits.append(path.relative_to(ROOT).as_posix())
    used_outside_config = [h for h in hits if not h.endswith(("core/config.py", "engine/serialize.py", "engine/settings.py", "ui/settings_dialog.py"))]
    check(
        "afterExtract（解压后删原包）有执行侧消费点",
        bool(used_outside_config),
        f"references={hits}",
    )


# ---------------------------------------------------------------------------
# 9. ProcessIoSampler.stop 后能否重新 start（潜伏问题）
# ---------------------------------------------------------------------------
def probe_sampler_restart():
    from prekikoeru.infra.sevenzip.speed import ProcessIoSampler

    sampler = ProcessIoSampler(interval=0.1).start()
    sampler.stop()
    sampler.start()
    try:
        sampler.add(0)  # 无效 pid，仅看线程是否活着
        alive = bool(sampler._thread and sampler._thread.is_alive())
    finally:
        sampler.stop()
    check("ProcessIoSampler 可以 stop 后再 start", alive, f"thread_alive={alive}, stop_flag={sampler._stop.is_set()}")


if __name__ == "__main__":
    BASE.mkdir(parents=True, exist_ok=True)
    probes = [
        probe_force_skipped,
        probe_output_root,
        probe_settings_validation,
        probe_delete_queued,
        probe_clear_running,
        probe_auto_pause,
        probe_metadata_hot_apply,
        probe_after_extract,
        probe_sampler_restart,
    ]
    for probe in probes:
        print("\n--", probe.__name__)
        try:
            probe()
        except Exception as err:  # noqa: BLE001
            import traceback

            traceback.print_exc()
            check(probe.__name__ + " 执行", False, repr(err))

    failed = [item for item in RESULTS if not item[1]]
    print("\n==== SUMMARY ====")
    print(f"{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    for name, ok, detail in failed:
        print("FAILED:", name, "|", detail)
