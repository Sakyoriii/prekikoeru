from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

from prekikoeru.core.passwords import TemporaryPasswordStore
from prekikoeru.core.scan import archive_disk_size, volume_entry_point
from prekikoeru.core.tasks import Stage, Task, TaskError, TaskStatus
from prekikoeru.infra.dlsite.errors import PK_NO_MATCH
from prekikoeru.infra.sqlite.state import TaskStore

TaskExecutor = Callable[[Task, threading.Event], None]
TaskRenamer = Callable[[Task, str], Optional[TaskError]]
EventCallback = Optional[Callable[["TaskEvent"], None]]


@dataclass
class TaskEvent:
    kind: str
    task: Task
    message: str = ""
    data: dict = field(default_factory=dict)


class TaskManager:
    """单/多 worker 任务队列。

    execute 在 worker 线程里跑；UI 只能通过 on_event 收事件，不得直接碰 widget。
    """

    def __init__(
        self,
        store: TaskStore,
        execute: TaskExecutor,
        *,
        max_workers: int = 2,
        on_event: EventCallback = None,
        skip_processed: bool = True,
        temp_passwords: Optional[TemporaryPasswordStore] = None,
        rename: Optional[TaskRenamer] = None,
    ):
        self.store = store
        self.execute = execute
        self.rename = rename
        self.max_workers = max(1, max_workers)
        self.on_event = on_event
        self.skip_processed = skip_processed
        self.temp_passwords = (
            temp_passwords
            if temp_passwords is not None
            else TemporaryPasswordStore(store.load_temp_passwords("default"))
        )

        self._queue: "queue.Queue" = queue.Queue()
        self._workers: List[threading.Thread] = []
        self._stop = threading.Event()
        self._resume = threading.Event()
        self._resume.set()
        self._cancel: Dict[str, threading.Event] = {}
        self._skipped = set()
        self._removed = set()
        # 队列项带 generation；cancel/skip/retry 时递增，旧的在途项自动作废。
        self._generation: Dict[str, int] = {}
        # 已从列表/DB 删除的任务：worker 结束后不得再 upsert 回来
        self._discarded = set()
        self._lock = threading.Lock()
        # 批次结束自动暂停：worker 真正取到过任务，队列变空时 watcher 暂停队列
        self._watcher: Optional[threading.Thread] = None
        self._batch_touched = False
        self._last_task: Optional[Task] = None
        self._auto_paused = False
        # 同一个源文件只保留一个未结束的任务；分卷成员也按入口卷归并
        self._by_source: Dict[str, Task] = {}
        self._seed_unfinished()

    def _seed_unfinished(self) -> None:
        """重启后把库里待补密码/待关注的任务登记回 _by_source，防止重复拖入叠第二行。"""
        list_unfinished = getattr(self.store, "list_unfinished", None)
        if not callable(list_unfinished):
            return
        try:
            for existing in list_unfinished():
                if existing.status in {
                    TaskStatus.NEEDS_PASSWORD,
                    TaskStatus.NEEDS_ATTENTION,
                    TaskStatus.INTERRUPTED,
                }:
                    self._by_source[self._source_key(existing.source)] = existing
                    self._generation.setdefault(existing.id, 0)
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _source_key(source: Path) -> str:
        try:
            return str(source.resolve()).lower()
        except OSError:
            return str(source).lower()

    # ---- lifecycle -----------------------------------------------------
    def start(self) -> None:
        if self._workers and any(w.is_alive() for w in self._workers):
            return
        self._stop.clear()
        self._workers = [
            threading.Thread(target=self._worker, name=f"prekikoeru-worker-{i}", daemon=True)
            for i in range(self.max_workers)
        ]
        for worker in self._workers:
            worker.start()
        if self._watcher is None or not self._watcher.is_alive():
            self._watcher = threading.Thread(
                target=self._watch_batch, name="prekikoeru-batch-watch", daemon=True
            )
            self._watcher.start()

    def shutdown(self, wait: bool = True) -> None:
        # 先让所有在途任务取消，再 join：多 worker 时只发哨兵不够，
        # 正在解压的 worker 会继续写盘，而 Runtime.close() 随后就关掉共享 client。
        self._stop.set()
        with self._lock:
            for event in self._cancel.values():
                event.set()
        self._resume.set()
        for _ in self._workers:
            self._queue.put(None)
        if wait:
            for worker in self._workers:
                worker.join(timeout=30)
            watcher = self._watcher
            if watcher is not None:
                watcher.join(timeout=2)
        self._watcher = None

    def _watch_batch(self) -> None:
        """队列跑空后自动暂停，新任务必须再点“开始”（与 v1 Qt 一致）。"""
        while not self._stop.wait(0.2):
            self._finish_batch_if_idle()

    def _finish_batch_if_idle(self) -> None:
        with self._lock:
            if (
                not self._batch_touched
                or self._stop.is_set()
                or not self.is_idle()
            ):
                return
            if not self._resume.is_set() and self._auto_paused:
                return
            self._batch_touched = False
            self._auto_paused = True
            self._resume.clear()
            last = self._last_task
        if last is not None:
            self._emit("batch_done", last, "批次完成")

    def _clear_manual_pause_if_idle(self) -> None:
        """队列被清空/取消至空闲时，把手动暂停收束成自动暂停，避免会话一直卡在 paused。"""
        with self._lock:
            if self.is_idle() and not self._resume.is_set() and not self._auto_paused:
                self._auto_paused = True
                self._batch_touched = False

    def wait_idle(self, timeout: Optional[float] = None) -> bool:
        deadline = None if timeout is None else time.monotonic() + timeout
        while self._queue.unfinished_tasks:
            if deadline is not None and time.monotonic() > deadline:
                return False
            time.sleep(0.02)
        return True

    def is_idle(self) -> bool:
        return self._queue.unfinished_tasks == 0

    def pause(self) -> None:
        """暂停在任务之间生效；正在解压的任务不打断，先让它跑完。"""
        self._auto_paused = False
        self._resume.clear()

    def resume(self) -> None:
        self._auto_paused = False
        self._resume.set()

    def is_paused(self) -> bool:
        return not self._resume.is_set()

    def is_auto_paused(self) -> bool:
        return bool(self._auto_paused and not self._resume.is_set())

    def has_workers(self) -> bool:
        return any(worker.is_alive() for worker in self._workers)

    # ---- public API ----------------------------------------------------
    def submit(
        self,
        source: Path,
        parent_id: Optional[str] = None,
        *,
        force: bool = False,
        merge_into: Optional[Path] = None,
    ) -> Task:
        source = Path(source)
        try:
            source = volume_entry_point(source)
        except OSError:
            pass
        key = self._source_key(source)
        task = Task(
            source=source,
            parent_id=parent_id,
            merge_into=merge_into,
            source_size=archive_disk_size(source),
        )
        task.touch()
        # 查重 → 创建 → 入库 → 登记 → 入队必须在一个临界区里完成：
        # N 个 worker 可能同时提交同一个子包，分开加锁会生成两条任务、跑两遍。
        queued = False
        with self._lock:
            existing = self._by_source.get(key)
            if existing is not None and (
                not existing.status.is_terminal()
                or (existing.status is TaskStatus.SKIPPED and not force)
            ):
                return existing
            skipped = (
                self.skip_processed
                and not force
                and self.store.is_processed(source)
            )
            if skipped:
                task.status = TaskStatus.SKIPPED
                task.error = TaskError(
                    code="PK-0001",
                    message="该文件已处理过；需要重跑请用 force",
                )
                self.store.upsert_task(task)
                self._by_source.setdefault(key, task)
            else:
                self.store.upsert_task(task)
                self._cancel[task.id] = threading.Event()
                self._by_source[key] = task
                self._generation[task.id] = 0
                queued = True
        if not queued:
            self._emit("skipped", task, task.error.message if task.error else "")
            return task
        self._emit("queued", task)
        self._queue.put((task, 0))
        return task

    def submit_many(
        self,
        sources: Sequence[Path],
        *,
        force: bool = False,
        parent_id: Optional[str] = None,
        merge_into: Optional[Path] = None,
    ) -> List[Task]:
        """批量提交：同一批里折卷后同源的只留第一个。

        界面只管把路径丢进来，分卷归并和去重都在这里收口。
        """
        tasks: List[Task] = []
        seen = set()
        for raw in sources:
            try:
                source = volume_entry_point(Path(raw))
            except OSError:
                source = Path(raw)
            key = self._source_key(source)
            if key in seen:
                continue
            seen.add(key)
            tasks.append(
                self.submit(
                    source,
                    parent_id=parent_id,
                    force=force,
                    merge_into=merge_into,
                )
            )
        return tasks

    def discard(self, task_ids: Sequence[str], *, force: bool = False) -> int:
        """从列表里彻底删掉（含 state.db 行）。默认不删还没跑完的任务。

        force=True（清空/丢弃）时，运行中的任务会先收到取消信号；worker 结束
        后通过 _discarded 检查，不再把已删除的行 upsert 回来。
        """
        wanted = {task_id for task_id in task_ids if task_id}
        if not wanted:
            return 0
        with self._lock:
            removable = []
            for task_id in wanted:
                task = self.store.get_task(task_id)
                if force or task is None or task.status.is_terminal():
                    removable.append(task_id)
            if not removable:
                return 0
            # 删除父任务要把子包一起带走，避免留下 parent_id 指向不存在行的孤儿。
            expanded = set(removable)
            by_parent: Dict[Optional[str], List[str]] = {}
            for existing in self.store.list_tasks():
                by_parent.setdefault(existing.parent_id, []).append(existing.id)
            pending = list(expanded)
            while pending:
                parent_id = pending.pop()
                for child_id in by_parent.get(parent_id, ()):
                    if child_id not in expanded:
                        expanded.add(child_id)
                        pending.append(child_id)
            removable = list(expanded)
            for task_id in removable:
                self._discarded.add(task_id)
                self._generation[task_id] = self._generation.get(task_id, 0) + 1
                # 运行中的任务：给它一个取消信号，让 7z/流水线尽快退出。
                self._cancel.setdefault(task_id, threading.Event()).set()
            removed = self.store.delete_tasks(removable)
            for key, task in list(self._by_source.items()):
                if task.id in removable:
                    self._by_source.pop(key, None)
        return removed

    def remove_queued(self, task_ids: Sequence[str]) -> int:
        """从未开始的队列里移除任务，并删掉 state.db 行。

        只清队列不删库会留下 ghost：下次启动 mark_interrupted() 会把它当
        中断任务恢复出来。worker 已取走的项由 _discarded 在 worker 顶部拦掉。
        """
        remove = set(task_ids)
        if not remove:
            return 0
        with self._lock:
            removable = []
            for task_id in remove:
                task = self.store.get_task(task_id)
                if task is not None and task.status == TaskStatus.QUEUED:
                    removable.append(task_id)
                    self._discarded.add(task_id)
                    self._removed.add(task_id)
                    self._generation[task_id] = self._generation.get(task_id, 0) + 1
                    self._cancel.setdefault(task_id, threading.Event()).set()
            removed = self.store.delete_tasks(removable) if removable else 0
            for key, task in list(self._by_source.items()):
                if task.id in removable:
                    self._by_source.pop(key, None)
        self._drain_queue(remove)
        self._clear_manual_pause_if_idle()
        return removed

    def _drain_queue(self, remove_ids: set) -> int:
        """把队列里指定 id 的项取走；其它项（含 None 哨兵）原样放回。"""
        kept = []
        taken = []
        removed = 0
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            taken.append(item)
            if item is None:
                kept.append(item)
                continue
            task, _generation = item
            if task.id in remove_ids:
                removed += 1
            else:
                kept.append(item)
        # get_nowait 不减少 unfinished；先对所有取出项 task_done，再把保留项放回。
        for _ in taken:
            self._queue.task_done()
        for item in kept:
            self._queue.put(item)
        return removed

    def cancel(self, task_id: str) -> bool:
        task = self.store.get_task(task_id)
        if task is None:
            return False
        with self._lock:
            event = self._cancel.setdefault(task_id, threading.Event())
            event.set()
            self._skipped.discard(task_id)
        if task.status == TaskStatus.QUEUED:
            with self._lock:
                self._generation[task_id] = self._generation.get(task_id, 0) + 1
            task.status = TaskStatus.CANCELLED
            task.touch()
            self.store.upsert_task(task)
            self._drain_queue({task_id})
            self._clear_manual_pause_if_idle()
            self._emit("cancelled", task)
        else:
            self._emit("cancel_requested", task)
        return True

    def skip(self, task_id: str) -> bool:
        """跳过尚未开始的任务；运行中的任务退化为取消。"""
        task = self.store.get_task(task_id)
        if task is None:
            return False
        if task.status == TaskStatus.QUEUED:
            with self._lock:
                self._generation[task.id] = self._generation.get(task.id, 0) + 1
            task.status = TaskStatus.SKIPPED
            task.error = TaskError(code="PK-0002", message="用户跳过")
            task.touch()
            self.store.upsert_task(task)
            self._drain_queue({task.id})
            self._clear_manual_pause_if_idle()
            with self._lock:
                self._skipped.add(task.id)
            self._emit("skipped", task, task.error.message)
            return True
        if task.status in {
            TaskStatus.PROBING,
            TaskStatus.EXTRACTING,
            TaskStatus.UNNESTING,
            TaskStatus.SCANNING,
            TaskStatus.INSERT_RJ,
            TaskStatus.FILTERING,
            TaskStatus.RENAMING,
        }:
            return self.cancel(task_id)
        return False

    _RETRYABLE_STATUSES = frozenset(
        {
            TaskStatus.DONE,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
            TaskStatus.SKIPPED,
            TaskStatus.INTERRUPTED,
            TaskStatus.NEEDS_PASSWORD,
            TaskStatus.NEEDS_ATTENTION,
        }
    )
    _CHILD_RETRYABLE_STATUSES = frozenset(
        {
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
            TaskStatus.SKIPPED,
            TaskStatus.INTERRUPTED,
            TaskStatus.NEEDS_PASSWORD,
            TaskStatus.NEEDS_ATTENTION,
        }
    )

    @staticmethod
    def _is_no_match(task: Task) -> bool:
        return (
            task.status == TaskStatus.NEEDS_ATTENTION
            and task.error is not None
            and task.error.code == PK_NO_MATCH
        )

    def _collect_retryable_descendants(
        self,
        parent_id: str,
        children_by_parent: Dict[Optional[str], List[Task]],
        seen: Optional[set] = None,
    ) -> List[Task]:
        """按树顺序收集所有可重试的未完成子包（已 DONE 或待补 RJ 的中间节点继续向下找）。"""
        visited = seen if seen is not None else {parent_id}
        result: List[Task] = []
        for child in children_by_parent.get(parent_id, ()):
            if child.id in visited:
                continue
            visited.add(child.id)
            if child.status == TaskStatus.DONE or self._is_no_match(child):
                result.extend(
                    self._collect_retryable_descendants(child.id, children_by_parent, visited)
                )
            elif child.status in self._CHILD_RETRYABLE_STATUSES:
                nested = self._collect_retryable_descendants(
                    child.id, children_by_parent, visited
                )
                if nested:
                    result.extend(nested)
                else:
                    result.append(child)
            else:
                result.extend(
                    self._collect_retryable_descendants(child.id, children_by_parent, visited)
                )
        return result

    def _has_active_descendant(
        self,
        parent_id: str,
        children_by_parent: Dict[Optional[str], List[Task]],
    ) -> bool:
        stack = list(children_by_parent.get(parent_id, ()))
        visited = {parent_id}
        while stack:
            child = stack.pop()
            if child.id in visited:
                continue
            visited.add(child.id)
            if child.status not in self._RETRYABLE_STATUSES:
                return True
            stack.extend(children_by_parent.get(child.id, ()))
        return False

    def _requeue_single(
        self,
        task: Task,
        *,
        all_tasks: Optional[Dict[str, Task]] = None,
    ) -> None:
        if task.parent_id and task.merge_into is None and all_tasks is not None:
            parent = all_tasks.get(task.parent_id)
            if parent is not None and parent.output_root is not None:
                task.merge_into = parent.output_root
        if task.source_size <= 0:
            task.source_size = archive_disk_size(task.source)
        task.status = TaskStatus.QUEUED
        task.stage = None
        task.error = None
        task.progress = 0.0
        task.current_file = None
        task.password = None
        task.attempts = 0
        task.output_root = None
        task.touch()
        self.store.upsert_task(task)
        with self._lock:
            self._cancel[task.id] = threading.Event()
            self._skipped.discard(task.id)
            self._by_source[self._source_key(task.source)] = task
            generation = self._generation.get(task.id, 0) + 1
            self._generation[task.id] = generation
        self._emit("requeued", task)
        self._queue.put((task, generation))

    def retry(self, task_id: str) -> bool:
        """复用原 Task 重新排队；点父级包重试时自动级联重试未完成子包。"""
        task = self.store.get_task(task_id)
        if task is None:
            return False
        if task.status not in self._RETRYABLE_STATUSES:
            return False

        all_list = self.store.list_tasks() if hasattr(self.store, "list_tasks") else [task]
        all_tasks = {item.id: item for item in all_list}
        all_tasks[task.id] = task
        children_by_parent: Dict[Optional[str], List[Task]] = {}
        for item in all_list:
            if item.parent_id:
                children_by_parent.setdefault(item.parent_id, []).append(item)

        child_targets = self._collect_retryable_descendants(task.id, children_by_parent)

        if child_targets:
            # 父包自身已解压完成（DONE 或仅待补 RJ）：直接重跑所有失败/未完成子包，
            # 避免重复解压已完成的父包；若子包文件已全被删而父包仍在则退回重跑父包。
            parent_extracted = task.status == TaskStatus.DONE or self._is_no_match(task)
            if parent_extracted:
                parent_exists = task.source.exists()
                all_children_missing = parent_exists and all(
                    not child.source.exists() for child in child_targets
                )
                if not all_children_missing:
                    for child in child_targets:
                        self._requeue_single(child, all_tasks=all_tasks)
                    if self._auto_paused:
                        self.resume()
                    return True
            else:
                # 父包自身也处于失败/中断/跳过等状态：父包与子包一并重排队。
                self._requeue_single(task, all_tasks=all_tasks)
                for child in child_targets:
                    self._requeue_single(child, all_tasks=all_tasks)
                if self._auto_paused:
                    self.resume()
                return True
        elif task.status == TaskStatus.DONE and self._has_active_descendant(
            task.id, children_by_parent
        ):
            # 父包已完成且仍有子包在排队/解压中，不重复触发父包。
            return False

        self._requeue_single(task, all_tasks=all_tasks)
        # 明确点“重试”说明用户希望它继续跑；用户手动暂停时不会走到这里。
        if self._auto_paused:
            self.resume()
        return True

    @classmethod
    def _is_restartable(cls, task: Task) -> bool:
        """是否属于「一键全部重启」应重跑的未完成/已停止任务。

        包含：失败、上次中断、取消、手动跳过（非 PK-0001）、非待补 RJ 的需关注、待密码；
        排除：已完成、历史已处理跳过（PK-0001）、仅待补 RJ（PK-2003）、排队中/运行中。
        """
        if task.status in {
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
            TaskStatus.INTERRUPTED,
            TaskStatus.NEEDS_PASSWORD,
        }:
            return True
        if task.status == TaskStatus.SKIPPED:
            return not (task.error is not None and task.error.code == "PK-0001")
        if task.status == TaskStatus.NEEDS_ATTENTION:
            return not cls._is_no_match(task)
        return False

    def _collect_restartable_subtree(
        self,
        task: Task,
        children_by_parent: Dict[Optional[str], List[Task]],
        seen: set,
    ) -> List[Task]:
        if task.id in seen:
            return []
        seen.add(task.id)
        if task.status == TaskStatus.DONE or self._is_no_match(task):
            children_targets: List[Task] = []
            for child in children_by_parent.get(task.id, ()):
                children_targets.extend(
                    self._collect_restartable_subtree(child, children_by_parent, seen)
                )
            if (
                children_targets
                and task.source.exists()
                and all(not child.source.exists() for child in children_targets)
            ):
                return [task]
            return children_targets
        if self._is_restartable(task):
            nested: List[Task] = []
            for child in children_by_parent.get(task.id, ()):
                nested.extend(
                    self._collect_restartable_subtree(child, children_by_parent, seen)
                )
            return [task, *nested]
        # 排队/运行中节点跳过自身，仍检查后代
        nested = []
        for child in children_by_parent.get(task.id, ()):
            nested.extend(
                self._collect_restartable_subtree(child, children_by_parent, seen)
            )
        return nested

    def retry_all(self) -> List[Task]:
        """一键重启所有可重启的未完成/已停止任务（跳过已完成、历史已处理和待补 RJ）。"""
        all_list = self.store.list_tasks() if hasattr(self.store, "list_tasks") else []
        if not all_list:
            return []
        all_tasks = {item.id: item for item in all_list}
        children_by_parent: Dict[Optional[str], List[Task]] = {}
        for item in all_list:
            if item.parent_id:
                children_by_parent.setdefault(item.parent_id, []).append(item)

        roots = [
            item
            for item in all_list
            if not item.parent_id or item.parent_id not in all_tasks
        ]
        seen: set = set()
        targets: List[Task] = []
        for root in roots:
            targets.extend(
                self._collect_restartable_subtree(root, children_by_parent, seen)
            )
        if not targets:
            return []
        for target in targets:
            self._requeue_single(target, all_tasks=all_tasks)
        if self.is_paused():
            self.resume()
        return targets

    def requeue_interrupted(self) -> List[Task]:
        tasks = self.store.list_tasks(TaskStatus.INTERRUPTED)
        for task in tasks:
            self.retry(task.id)
        return tasks

    def discard_interrupted(self) -> List[Task]:
        tasks = self.store.list_tasks(TaskStatus.INTERRUPTED)
        for task in tasks:
            task.status = TaskStatus.SKIPPED
            task.error = TaskError(code="PK-0003", message="已丢弃上次中断的任务", stage=task.stage)
            task.touch()
            self.store.upsert_task(task)
            self._emit("skipped", task, task.error.message)
        return tasks

    def requeue_password_failed(self, extra_passwords: Optional[Sequence[str]] = None) -> List[Task]:
        if extra_passwords:
            self.temp_passwords.add_many(extra_passwords)
            self.store.save_temp_passwords(self.temp_passwords.items)
        tasks = self.store.list_tasks(TaskStatus.NEEDS_PASSWORD)
        for task in tasks:
            task.status = TaskStatus.QUEUED
            task.stage = Stage.EXTRACT
            task.error = None
            task.attempts = 0
            task.touch()
            self.store.upsert_task(task)
            with self._lock:
                self._cancel[task.id] = threading.Event()
                self._skipped.discard(task.id)
                generation = self._generation.get(task.id, 0) + 1
                self._generation[task.id] = generation
            self._emit("requeued", task)
            self._queue.put((task, generation))
        if tasks and self._auto_paused:
            self.resume()
        return tasks

    def retry_rename(self, task_id: str, rjcode: str) -> Task:
        """补 RJ 后只重跑改名：复用已解压目录，不重新解压。

        只接受「未匹配到作品」的 NEEDS_ATTENTION 任务；其它状态说明不需要补号。
        """
        if self.rename is None:
            raise RuntimeError("当前运行时没有重命名能力")
        task = self.store.get_task(task_id)
        if task is None:
            raise KeyError(task_id)
        if (
            task.status != TaskStatus.NEEDS_ATTENTION
            or task.error is None
            or task.error.code != PK_NO_MATCH
        ):
            raise ValueError("只有「未匹配到作品」的任务可以补 RJ")
        error = self.rename(task, rjcode)
        task.touch()
        if error is None:
            task.status = TaskStatus.DONE
            task.progress = 1.0
            task.error = None
        else:
            task.status = TaskStatus.NEEDS_ATTENTION
            task.progress = 0.99
            task.error = error
        if self._persist(task):
            self._emit("done" if error is None else "needs_attention", task)
            if error is None:
                self._sync_processed_tree(task)
        return task

    def set_rj(self, task_id: str, rjcode: str) -> Task:
        """添加后可随时补 RJ：排队/运行中只记覆盖值，待补状态就立刻改名。

        覆盖值优先于目录名里的 RJ；排队中的任务对象和 worker 是同一个实例，
        改了它对后续改名立即生效。
        """
        with self._lock:
            live = next((task for task in self._by_source.values() if task.id == task_id), None)
        task = live or self.store.get_task(task_id)
        if task is None:
            raise KeyError(task_id)
        task.rj_override = rjcode
        task.touch()
        self.store.upsert_task(task)
        if (
            self.rename is not None
            and task.status == TaskStatus.NEEDS_ATTENTION
            and task.error is not None
            and task.error.code == PK_NO_MATCH
            and task.output_root is not None
        ):
            return self.retry_rename(task_id, rjcode)
        self._emit("rj", task)
        return task

    def update_task(self, task: Task) -> None:
        task.touch()
        self.store.upsert_task(task)

    def emit(self, kind: str, task: Task, message: str = "", **data) -> None:
        self._emit(kind, task, message=message, data=data)

    # ---- internals -----------------------------------------------------
    def _worker(self) -> None:
        while True:
            while not self._resume.is_set() and not self._stop.is_set():
                self._resume.wait(0.1)
            if self._stop.is_set():
                return
            item = self._queue.get()
            try:
                if item is None or self._stop.is_set():
                    return
                # 暂停发生在 worker 已经阻塞在 queue.get() 时也要生效：
                # 拿到任务后先等 resume，避免批次结束后的新任务自动开跑。
                while not self._resume.is_set() and not self._stop.is_set():
                    self._resume.wait(0.1)
                if self._stop.is_set():
                    return
                task, generation = item
                with self._lock:
                    stale = generation != self._generation.get(task.id, 0)
                    discarded = task.id in self._discarded
                    removed = task.id in self._removed
                    self._removed.discard(task.id)
                if stale or discarded:
                    continue
                with self._lock:
                    self._batch_touched = True
                    self._last_task = task
                if removed:
                    task.status = TaskStatus.SKIPPED
                    task.error = TaskError(code="PK-0002", message="用户删除")
                    task.touch()
                    self._persist(task)
                    continue
                with self._lock:
                    cancel = self._cancel.setdefault(task.id, threading.Event())
                    skipped = task.id in self._skipped
                    self._skipped.discard(task.id)
                if skipped:
                    task.status = TaskStatus.SKIPPED
                    task.error = TaskError(code="PK-0002", message="用户跳过")
                if cancel.is_set() or task.status in (
                    TaskStatus.CANCELLED,
                    TaskStatus.SKIPPED,
                ):
                    if task.status != TaskStatus.SKIPPED:
                        task.status = TaskStatus.CANCELLED
                    task.touch()
                    if not self._persist(task):
                        continue
                    self._emit(
                        "skipped" if task.status == TaskStatus.SKIPPED else "cancelled",
                        task,
                    )
                    continue

                task.status = TaskStatus.PROBING
                task.started_at = datetime.now()
                task.finished_at = None
                task.touch()
                if not self._persist(task):
                    continue
                self._emit("started", task)
                try:
                    self.execute(task, cancel)
                except Exception as err:  # noqa: BLE001 - worker 必须兜底
                    task.status = TaskStatus.FAILED
                    task.error = TaskError(
                        code=getattr(err, "code", "PK-9000"),
                        message=str(err),
                        stage=task.stage,
                        detail=getattr(err, "detail", None),
                    )
                    task.finished_at = datetime.now()
                    task.touch()
                    if not self._persist(task):
                        continue
                    self._emit("failed", task, str(err))
                    continue

                if cancel.is_set():
                    task.status = TaskStatus.CANCELLED
                elif task.status not in {
                    TaskStatus.DONE,
                    TaskStatus.SKIPPED,
                    TaskStatus.FAILED,
                    TaskStatus.CANCELLED,
                    TaskStatus.NEEDS_PASSWORD,
                    TaskStatus.NEEDS_ATTENTION,
                }:
                    task.status = TaskStatus.DONE
                task.finished_at = datetime.now()
                task.touch()
                # 清空/删除可能发生在 execute 期间；已删除的任务不要再写回 DB。
                if not self._persist(task):
                    continue
                if task.status == TaskStatus.CANCELLED:
                    self._emit("cancelled", task)
                elif task.status == TaskStatus.DONE:
                    self._emit("done", task)
                else:
                    self._emit(task.status.value, task)
                if task.status == TaskStatus.DONE:
                    self._sync_processed_tree(task)
                elif task.parent_id and task.status in {
                    TaskStatus.FAILED,
                    TaskStatus.NEEDS_PASSWORD,
                    TaskStatus.NEEDS_ATTENTION,
                    TaskStatus.CANCELLED,
                }:
                    self._unmark_ancestors_processed(task)
            finally:
                self._queue.task_done()
                self._finish_batch_if_idle()

    def _persist(self, task: Task) -> bool:
        """写 task；如果它已被删除（discarded），返回 False 且不再复活。"""
        with self._lock:
            if task.id in self._discarded:
                return False
            self.store.upsert_task(task)
            return True

    def _mark_processed(self, task: Task) -> None:
        try:
            stat = task.source.stat()
        except OSError:
            return
        self.store.mark_processed(task.source, stat.st_size, stat.st_mtime)

    def _sync_processed_tree(self, task: Task) -> None:
        """只有任务自身与全部后代子包都 DONE 时才记入 processed；子包完成后回溯父链补记。"""
        list_tasks = getattr(self.store, "list_tasks", None)
        if not callable(list_tasks):
            self._mark_processed(task)
            return
        all_tasks = {item.id: item for item in list_tasks()}
        all_tasks[task.id] = task
        children_by_parent: Dict[Optional[str], List[Task]] = {}
        for item in all_tasks.values():
            if item.parent_id:
                children_by_parent.setdefault(item.parent_id, []).append(item)

        def subtree_done(node: Task) -> bool:
            if node.status != TaskStatus.DONE:
                return False
            stack = list(children_by_parent.get(node.id, ()))
            visited = {node.id}
            while stack:
                child = stack.pop()
                if child.id in visited:
                    continue
                visited.add(child.id)
                if child.status != TaskStatus.DONE:
                    return False
                stack.extend(children_by_parent.get(child.id, ()))
            return True

        current: Optional[Task] = task
        seen = set()
        while current is not None and current.id not in seen:
            seen.add(current.id)
            if not subtree_done(current):
                break
            self._mark_processed(current)
            current = all_tasks.get(current.parent_id) if current.parent_id else None

    def _unmark_ancestors_processed(self, task: Task) -> None:
        """子包未完成/失败时确保祖先外层包不在 processed 表里，避免重拖外层包被 PK-0001 误跳。"""
        unmark = getattr(self.store, "unmark_processed", None)
        list_tasks = getattr(self.store, "list_tasks", None)
        if not callable(unmark) or not callable(list_tasks):
            return
        all_tasks = {item.id: item for item in list_tasks()}
        parent_id = task.parent_id
        seen = set()
        while parent_id and parent_id not in seen:
            seen.add(parent_id)
            parent = all_tasks.get(parent_id)
            if parent is None:
                break
            try:
                unmark(parent.source)
            except OSError:
                pass
            parent_id = parent.parent_id

    def _emit(self, kind: str, task: Task, message: str = "", data: Optional[dict] = None) -> None:
        if self.on_event is None:
            return
        with self._lock:
            if task.id in self._discarded:
                return
        try:
            self.on_event(TaskEvent(kind=kind, task=task, message=message, data=data or {}))
        except Exception:  # UI 回调异常不能杀死 worker
            pass
