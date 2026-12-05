"""引擎的服务层：把 Runtime 的 TaskEvent 翻成总线事件，并提供快照。

这一层不碰 FastAPI，方便直接用测试调用。
"""

from __future__ import annotations

import copy
import os
import re
import sys
import threading
import time
import uuid
from collections import deque
from datetime import datetime
from itertools import islice
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional

import yaml

from prekikoeru.app.task_manager import TaskEvent
from prekikoeru.core.config import save_config, validate_config
from prekikoeru.core.paths import same_volume, writable_error
from prekikoeru.core.scan import expand_inputs
from prekikoeru.core.tasks import Task, TaskStatus
from prekikoeru.engine.events import EventBus
from prekikoeru.engine.serialize import counts_of, settings_dict, task_dict
from prekikoeru.engine.settings import SettingsError, apply_settings
from prekikoeru.infra.dlsite.client import DlsiteClient, HttpxTransport


class EngineError(Exception):
    """带 HTTP 状态码的业务错误，由 api 层转成响应。"""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message

# 进度最多 10Hz/任务；控制事件不节流
PROGRESS_INTERVAL = 0.1

# 这些 kind 属于「任务内容有变」，统一发 task.updated
_STATE_KINDS = {
    "started",
    "done",
    "failed",
    "cancelled",
    "cancel_requested",
    "skipped",
    "requeued",
    "needs_password",
    "needs_attention",
    "interrupted",
    "queued",
}


class EngineService:
    def __init__(self, runtime: Any, bus: Optional[EventBus] = None) -> None:
        self.runtime = runtime
        self.bus = bus or EventBus(capacity=500)
        self._lock = threading.Lock()
        self._tasks: Dict[str, Task] = {}
        self._last_progress: Dict[str, float] = {}
        self._log_lines: Deque[str] = deque(maxlen=2000)
        self.started_at = datetime.now()
        self.session_id = uuid.uuid4().hex[:12]
        # 会话计时：按过「开始」之后、队列真正在动的时间（暂停和空闲不计）
        self._clock_lock = threading.Lock()
        self._elapsed_sec = 0.0
        self._active_since: Optional[float] = None
        self._clocked = False
        self._seed()

    # ---- 初始化 --------------------------------------------------------
    def _log(self, message: str) -> None:
        """轻量内存日志；不落密码/口令，只记任务与配置动作。"""
        self._log_lines.append(f"{datetime.now().strftime('%H:%M:%S')} {message}")

    def _seed(self) -> None:
        try:
            unfinished = self.runtime.store.list_unfinished()
            all_tasks = {task.id: task for task in self.runtime.store.list_tasks()}
            needed = {task.id for task in unfinished}
            pending = list(unfinished)
            # 子任务未完成、父任务已 done 时，也要把父上下文带回来；
            # 否则前端 buildTree 只从 parentId=None 建树，子任务会整行消失。
            while pending:
                task = pending.pop()
                parent_id = task.parent_id
                if not parent_id or parent_id in needed:
                    continue
                parent = all_tasks.get(parent_id)
                if parent is not None:
                    needed.add(parent_id)
                    pending.append(parent)
            for task_id in needed:
                task = all_tasks.get(task_id)
                if task is not None:
                    self._tasks[task_id] = task
        except Exception:  # noqa: BLE001 - 状态库读不出来也要能开界面
            pass

    def attach(self) -> "EngineService":
        """接管 Runtime 的事件回调（保留 Qt 侧原来的回调并转调）。"""
        manager = getattr(self.runtime, "manager", None)
        if manager is None:
            return self
        previous = manager.on_event

        def on_event(event: TaskEvent) -> None:
            self.handle_event(event)
            if previous is not None:
                previous(event)

        manager.on_event = on_event
        return self

    # ---- 事件 ----------------------------------------------------------
    def handle_event(self, event: TaskEvent) -> None:
        task = event.task
        kind = event.kind
        with self._lock:
            known = task.id in self._tasks
            self._tasks[task.id] = task

        if kind == "progress":
            if not self._throttled(task.id):
                self.bus.publish("task.progress", task=task_dict(task))
            return

        if kind == "batch_done":
            with self._lock:
                counts = counts_of(list(self._tasks.values()))
            self._log(f"batch done {counts}")
            self.bus.publish("batch.done", counts=counts)
            self.bus.publish("session", session=self.session())
            return

        if kind in _STATE_KINDS:
            message = f"{kind}: {task.name}"
            if kind in {"failed", "needs_password", "needs_attention"} and task.error:
                message += f" ({task.error.code} {task.error.message})"
            self._log(message)
            if not known:
                self.bus.publish("task.added", task=task_dict(task))
            self.bus.publish("task.updated", task=task_dict(task), reason=kind)
            if task.status is TaskStatus.NEEDS_PASSWORD:
                self.bus.publish("password.required", task=task_dict(task))
            self.bus.publish("session", session=self.session())
            if kind == "done" and task.status is TaskStatus.DONE:
                # 解压成功可能刚给密码库计了一次命中：立刻落盘，别等关窗口
                try:
                    self._save_library()
                except Exception:  # noqa: BLE001 - 落盘失败不影响任务完成
                    pass
            return

        # 其余（例如自定义阶段的 emit）一律当状态更新
        self.bus.publish("task.updated", task=task_dict(task), reason=kind)

    def _throttled(self, task_id: str) -> bool:
        now = time.monotonic()
        last = self._last_progress.get(task_id, 0.0)
        if now - last < PROGRESS_INTERVAL:
            return True
        self._last_progress[task_id] = now
        return False

    # ---- 查询 ----------------------------------------------------------
    def session(self) -> Dict[str, Any]:
        manager = getattr(self.runtime, "manager", None)
        running = any(
            t.status
            in (
                TaskStatus.PROBING,
                TaskStatus.EXTRACTING,
                TaskStatus.UNNESTING,
                TaskStatus.SCANNING,
                TaskStatus.INSERT_RJ,
                TaskStatus.FILTERING,
                TaskStatus.RENAMING,
            )
            for t in self._tasks.values()
        )
        paused = bool(manager is not None and getattr(manager, "is_paused", lambda: False)())
        state = "paused" if paused else ("running" if running else "idle")
        return {
            "id": self.session_id,
            "state": state,
            "startedAt": self.started_at.isoformat(timespec="seconds"),
            "elapsedSec": int(self._clock(paused, running)),
            "lastSeq": self.bus.last_seq,
        }

    def _clock(self, paused: bool, running: bool) -> float:
        """已用时间：按过「开始」后、不暂停、队列里还有活在推进的秒数。

        空闲（队列跑完或还没开始）不计；暂停不计；这样它读起来就是「这批跑了多久」，
        而不是「程序开了多久」。
        """
        busy = running or any(t.status == TaskStatus.QUEUED for t in self._tasks.values())
        now = time.monotonic()
        with self._clock_lock:
            if self._clocked and busy and not paused:
                if self._active_since is None:
                    self._active_since = now
            elif self._active_since is not None:
                self._elapsed_sec += now - self._active_since
                self._active_since = None
            total = self._elapsed_sec
            if self._active_since is not None:
                total += now - self._active_since
            return total

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            tasks: List[Task] = list(self._tasks.values())
        return {
            "seq": self.bus.last_seq,
            "session": self.session(),
            "counts": counts_of(tasks),
            "tasks": [task_dict(t) for t in tasks],
            "settings": settings_dict(self.runtime.config),
            "output": str(self.runtime.config.paths.output),
        }

    def detail(self, task_id: str) -> Dict[str, Any]:
        """单条任务的完整信息：处理记录、包内结构、密码。

        这些字段体积大，不放进 snapshot/事件流，只在抽屉打开时按需取。
        密码按产品红线明文返回，不做遮罩。
        """
        with self._lock:
            task = self._tasks.get(task_id)
        if task is None:
            raise EngineError(404, "任务不存在")

        archive = task.archive
        entries: List[Dict[str, Any]] = []
        truncated = False
        if archive is not None:
            limit = 600
            for entry in archive.entries[:limit]:
                entries.append(
                    {
                        "path": entry.path,
                        "size": int(entry.size),
                        "isDir": bool(entry.is_dir),
                        "encrypted": bool(entry.encrypted),
                    }
                )
            truncated = len(archive.entries) > limit

        secret = task.password or ""
        password = {
            "used": bool(secret),
            "secret": secret,
            "attempts": int(task.attempts),
        }

        payload = task_dict(task)
        payload["archive"] = (
            {
                "format": archive.format,
                "totalSize": int(archive.total_size),
                "volumeCount": archive.volume_count,
                "isSplit": bool(archive.is_split),
                "solid": bool(archive.solid),
                "encrypted": bool(archive.encrypted),
                "entries": entries,
                "truncated": truncated,
            }
            if archive is not None
            else None
        )
        payload["password"] = password
        outputs: List[Dict[str, Any]] = []
        if task.output_root is not None:
            root = Path(task.output_root)
            if root.exists():
                try:
                    for path in islice(root.rglob("*"), 300):
                        try:
                            size = path.stat().st_size if path.is_file() else 0
                        except OSError:
                            size = 0
                        outputs.append(
                            {
                                "path": path.relative_to(root).as_posix(),
                                "size": int(size),
                                "isDir": path.is_dir(),
                            }
                        )
                except OSError:
                    outputs = []
        payload["outputs"] = outputs
        return payload

    def health(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "version": getattr(self.runtime.config, "version", 2),
            "uptimeSec": round((datetime.now() - self.started_at).total_seconds(), 1),
            "session": self.session(),
        }

    # ---- 写操作 --------------------------------------------------------
    def _manager(self) -> Any:
        manager = getattr(self.runtime, "manager", None)
        if manager is None:
            raise EngineError(409, "引擎没拿到任务管理器（7z 不可用或运行在只读模式）")
        return manager

    def add_tasks(self, paths: List[str], force: bool = False) -> Dict[str, Any]:
        manager = self._manager()
        added: List[str] = []
        skipped: List[str] = []
        cleaned = [text for text in paths if text and text.strip()]
        # 目录必须先展开成里面的压缩包；直接 submit 目录会被 7z 当成压缩包打开并失败。
        # 文件仍原样交给 TaskManager，分卷归并/去重仍在 manager 里做。
        expanded: List[Path] = []
        config = getattr(self.runtime, "config", None)
        stego = getattr(getattr(config, "extraction", None), "stego", None)
        extra_suffixes = stego.extensions if stego is not None and stego.enabled else ()
        for text in cleaned:
            path = Path(text)
            if path.is_dir():
                try:
                    expanded.extend(
                        expand_inputs([str(path)], extra_suffixes=extra_suffixes)
                    )
                except OSError as err:
                    raise EngineError(400, f"无法展开目录：{path}（{err}）") from err
            else:
                expanded.append(path)
        for task in manager.submit_many(expanded, force=force):
            if task.status is TaskStatus.SKIPPED:
                skipped.append(task.id)
            else:
                added.append(task.id)
            with self._lock:
                self._tasks[task.id] = task
        return {"ids": added, "skipped": skipped}

    def retry(self, task_id: str) -> bool:
        return self._manager().retry(task_id)

    def retry_rename(self, task_id: str, rjcode: str) -> Dict[str, Any]:
        """补 RJ 后只重跑改名；RJ 是单任务一对一，不做批量。"""
        value = (rjcode or "").strip().upper()
        if not re.fullmatch(r"[RBV]J\d{6,8}", value):
            raise EngineError(400, "RJ 号格式不对，例：RJ123456")
        manager = self._manager()
        try:
            task = manager.retry_rename(task_id, value)
        except KeyError:
            raise EngineError(404, "任务不存在") from None
        except ValueError as err:
            raise EngineError(409, str(err)) from err
        return task_dict(task)

    def set_rj(self, task_id: str, rjcode: str) -> Dict[str, Any]:
        """添加后随时补 RJ；任务已在待补状态时顺便只重跑改名。"""
        value = (rjcode or "").strip().upper()
        if not re.fullmatch(r"[RBV]J\d{6,8}", value):
            raise EngineError(400, "RJ 号格式不对，例：RJ123456")
        manager = self._manager()
        try:
            task = manager.set_rj(task_id, value)
        except KeyError:
            raise EngineError(404, "任务不存在") from None
        return task_dict(task)

    def resolve_rj_titles(self, rjcodes: List[str]) -> List[Dict[str, Any]]:
        """给补 RJ 的候选列表补作品名；查不到就留空，不影响候选本身。"""
        metadata = getattr(self.runtime, "metadata", None)
        renaming = self.runtime.config.renaming
        works: List[Dict[str, Any]] = []
        for raw in list(rjcodes)[:8]:
            code = str(raw or "").strip().upper()
            title = ""
            if metadata is not None and re.fullmatch(r"[RBV]J\d{6,8}", code):
                try:
                    work = metadata.resolve(
                        code,
                        title_order=tuple(renaming.title_language_order or ()),
                        rjcode_order=tuple(renaming.rjcode_language_order or ()),
                    )
                    title = str(getattr(work, "work_name", "") or "")
                except Exception:  # noqa: BLE001 - 候选名只是锦上添花
                    title = ""
            works.append({"rj": code, "title": title})
        return works

    def skip(self, task_id: str) -> bool:
        return self._manager().skip(task_id)

    def cancel(self, task_id: str) -> bool:
        return self._manager().cancel(task_id)

    def remove(self, task_id: str) -> int:
        """删掉一条任务：排队中的从队列拿掉，已结束/卡住的任务从库里删。"""
        manager = self._manager()
        store = getattr(manager, "store", None)
        task = store.get_task(task_id) if store is not None else None
        if task is None or task.status == TaskStatus.QUEUED:
            removed = manager.remove_queued([task_id])
            if removed:
                with self._lock:
                    self._tasks.pop(task_id, None)
                self.bus.publish("task.removed", taskId=task_id)
            return removed
        # NEEDS_PASSWORD / NEEDS_ATTENTION / INTERRUPTED 不是 is_terminal()，
        # 但 Web 的“删除/丢弃”必须能把它们清掉，否则会永远卡在列表里。
        force = task.status in {
            TaskStatus.NEEDS_PASSWORD,
            TaskStatus.NEEDS_ATTENTION,
            TaskStatus.INTERRUPTED,
        }
        removed = manager.discard([task_id], force=force)
        if removed:
            with self._lock:
                self._tasks.pop(task_id, None)
            self.bus.publish("task.removed", taskId=task_id)
        return removed

    def clear_tasks(self, *, all_tasks: bool = False) -> int:
        """清空列表。

        默认只清已经结束的任务（正在跑/排队的留着）；关窗时传 all_tasks=True，
        连排队的一起删掉——列表是会话级的，下次打开应该是空的。
        """
        manager = self._manager()
        if all_tasks:
            targets = [task.id for task in manager.store.list_tasks()]
        else:
            with self._lock:
                targets = [
                    task_id
                    for task_id, task in self._tasks.items()
                    if task.status.is_terminal()
                ]
        discarding = getattr(manager, "discard", None)
        removed = discarding(targets, force=all_tasks) if discarding is not None else 0
        if removed:
            with self._lock:
                if all_tasks:
                    self._tasks.clear()
                else:
                    for task_id in targets:
                        self._tasks.pop(task_id, None)
            self.bus.publish("tasks.cleared", removed=removed)
        return removed

    def pause(self) -> Dict[str, Any]:
        self._manager().pause()
        self.bus.publish("session", session=self.session())
        return self.session()

    def start(self) -> Dict[str, Any]:
        """开始跑队列。队列已空或已在跑时是幂等的。"""
        manager = self._manager()
        self._clocked = True
        manager.start()
        manager.resume()
        self.bus.publish("session", session=self.session())
        return self.session()

    def resume(self) -> Dict[str, Any]:
        self._manager().resume()
        self.bus.publish("session", session=self.session())
        return self.session()

    def _settings_errors(self, patch: Dict[str, Any]) -> List[str]:
        try:
            candidate = copy.deepcopy(self.runtime.config)
            apply_settings(candidate, patch)
        except SettingsError as err:
            return [str(err)]
        errors = list(validate_config(candidate))
        output_error = writable_error(Path(candidate.paths.output))
        if output_error is not None:
            errors.append(f"output: 目录不可写：{output_error}")
        if candidate.deletion.mode == "recycle":
            recycle_error = writable_error(Path(candidate.paths.recycle))
            if recycle_error is not None:
                errors.append(f"recycle: 回收站不可写：{recycle_error}")
        return errors

    def validate_settings(self, patch: Dict[str, Any]) -> List[str]:
        """只校验不落盘，给设置页“校验”按钮用。"""
        return self._settings_errors(patch)

    def settings_warnings(self, patch: Dict[str, Any]) -> List[str]:
        """非阻塞提醒：保存照常成功，但要把代价告诉用户。

        目前只有一条：逻辑删除的回收站和输出目录不在同一卷时，删除会从 rename
        退化成复制+删除，等于每个包多读多写一遍，解压速度会明显下降。
        """
        try:
            candidate = copy.deepcopy(self.runtime.config)
            apply_settings(candidate, patch)
        except SettingsError:
            return []
        output = str(candidate.paths.output or "").strip()
        recycle = str(candidate.paths.recycle or "").strip()
        if candidate.deletion.mode != "recycle" or not output or not recycle:
            return []
        if same_volume(Path(output), Path(recycle)):
            return []
        return [
            "回收站与输出目录不在同一个分区：逻辑删除会从「改名」退化成「复制后删除」，"
            "每清理一个包都要整份读一遍再写一遍，解压会明显变慢。"
            "建议把回收站放到输出目录所在分区。"
        ]

    def export_settings_yaml(self, patch: Dict[str, Any]) -> str:
        """导出与 v1 兼容的扁平 YAML；不写盘。"""
        try:
            candidate = copy.deepcopy(self.runtime.config)
            apply_settings(candidate, patch)
        except SettingsError:
            raise
        return yaml.safe_dump(
            settings_dict(candidate), allow_unicode=True, sort_keys=False
        )

    def import_settings_yaml(self, text: str) -> Dict[str, Any]:
        """解析 YAML/JSON 设置文本；返回扁平或 {settings: ...} 里的对象。"""
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError as err:
            raise SettingsError("settings", f"不是有效的 YAML：{err}") from err
        if not isinstance(data, dict):
            raise SettingsError("settings", "设置文件必须是对象")
        settings = data.get("settings", data)
        if not isinstance(settings, dict):
            raise SettingsError("settings", "settings 字段必须是对象")
        return settings

    def save_settings(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        # 先在副本上应用补丁并跑完整校验，避免把 config 改坏后再拒绝。
        errors = self._settings_errors(patch)
        if errors:
            raise SettingsError("settings", "；".join(errors))

        apply_settings(self.runtime.config, patch)
        save_config(self.runtime.config, self.runtime.config_path)
        # 输出目录不是纯展示配置：Pipeline 在构造时缓存了 output_root，
        # 不跟着改的话界面显示新目录、文件仍写旧目录。
        pipeline = getattr(self.runtime, "pipeline", None)
        if pipeline is not None:
            pipeline.output_root = Path(self.runtime.config.paths.output)
        # proxy/超时是 transport 构造参数，只改 config 不会生效；和 Qt 版一样重建 client。
        metadata = getattr(self.runtime, "metadata", None)
        if metadata is not None:
            old_client = getattr(metadata, "client", None)
            meta = self.runtime.config.metadata
            metadata.client = DlsiteClient(
                HttpxTransport(
                    proxy=meta.proxy,
                    connect_timeout=meta.connect_timeout,
                    read_timeout=meta.read_timeout,
                )
            )
            close = getattr(old_client, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # noqa: BLE001 - 旧连接关闭失败不影响保存
                    pass
        payload = settings_dict(self.runtime.config)
        self._log("settings saved")
        self.bus.publish("settings.changed", settings=payload)
        return payload

    # ---- 密码 ----------------------------------------------------------
    def passwords(self) -> Dict[str, Any]:
        library = self.runtime.library
        return {
            "library": [entry.to_dict() for entry in library.entries],
            "temp": list(self.runtime.temp_passwords.items),
        }

    def add_password(self, secret: str, note: str = "", enabled: bool = True) -> Dict[str, Any]:
        entry = self.runtime.library.add(secret, note=note, enabled=enabled)
        if entry is None:
            raise EngineError(400, "密码不能为空")
        self._save_library()
        return entry.to_dict()

    def remove_password(self, ident: str) -> bool:
        removed = self.runtime.library.remove(ident)
        if removed:
            self._save_library()
        return removed

    def update_password(
        self, ident: str, *, secret: Optional[str] = None, note: Optional[str] = None
    ) -> Dict[str, Any]:
        library = self.runtime.library
        entry = library.find_by_id(ident) or library.find(ident)
        if entry is None:
            raise EngineError(404, "密码不存在")
        if secret is not None:
            cleaned = secret.strip()
            if not cleaned:
                raise EngineError(400, "密码不能为空")
            duplicate = library.find(cleaned)
            if duplicate is not None and duplicate is not entry:
                raise EngineError(400, "密码库里已有同一条密码")
            entry.secret = cleaned
        if note is not None:
            entry.note = note
        self._save_library()
        return entry.to_dict()

    def apply_temp_passwords(self, secrets: List[str]) -> Dict[str, Any]:
        manager = self._manager()
        cleaned = [s.strip() for s in secrets if s and s.strip()]
        # 与 API 文档一致：整批覆盖，不是追加；否则删除某一行不会生效。
        self.runtime.temp_passwords.clear()
        if cleaned:
            self.runtime.add_passwords(cleaned)
        else:
            self.runtime.store.save_temp_passwords([])
        tasks = manager.requeue_password_failed()
        return {"temp": list(self.runtime.temp_passwords.items), "requeued": [t.id for t in tasks]}

    def clear_temp_passwords(self) -> None:
        self.runtime.temp_passwords.clear()
        self.runtime.store.clear_temp_passwords()

    def _save_library(self) -> None:
        self.runtime.library.save(self.runtime.paths.passwords)

    # ---- 打开输出目录 ----------------------------------------------------
    def set_task_password(self, task_id: str, secret: str, remember: bool = False) -> bool:
        """给单个任务补密码：进临时密码表（本次会话有效），可选存进密码库，然后重排队。"""
        manager = self._manager()
        cleaned = secret.strip()
        if not cleaned:
            raise EngineError(400, "密码不能为空")
        if remember:
            entry = self.runtime.library.add(cleaned)
            if entry is not None:
                self._save_library()
        self.runtime.temp_passwords.add(cleaned)
        ok = bool(manager.retry(task_id))
        if not ok:
            raise EngineError(409, "这个任务现在不能重试")
        return ok

    def reveal(self, task_id: str = "", *, target: Optional[str] = None) -> str:
        """打开目录：target=recycle/output 走配置，否则按任务输出目录回退到输出根。"""
        if target == "recycle":
            raw = str(self.runtime.config.paths.recycle or "").strip()
            if not raw:
                raise EngineError(404, "没有配置回收站目录")
            path = Path(raw)
            try:
                path.mkdir(parents=True, exist_ok=True)
            except OSError as err:
                raise EngineError(409, f"回收站目录不可用：{err}") from err
            return self._open_path(path)
        if target == "output":
            return self._open_path(Path(self.runtime.output_dir))
        with self._lock:
            task = self._tasks.get(task_id)
        target_path = Path(task.output_root) if task and task.output_root else None
        if target_path is None or not target_path.exists():
            target_path = Path(self.runtime.output_dir)
        if not target_path.exists():
            raise EngineError(404, "输出目录不存在")
        return self._open_path(target_path)

    @staticmethod
    def _open_path(path: Path) -> str:
        if sys.platform == "win32":
            os.startfile(str(path))  # type: ignore[attr-defined]
        return str(path)

    # ---- 日志 / 诊断 ---------------------------------------------------
    def logs(self, limit: int = 200) -> List[Dict[str, Any]]:
        """按需拉取最近内存日志；不进事件流，避免刷屏。"""
        lines = list(self._log_lines)[-max(1, min(int(limit), 2000)):]
        return [{"text": line} for line in lines]

    def diagnostics(self) -> Dict[str, Any]:
        """给前端“诊断”弹窗：环境检查 + 最近日志 + 计数；不含密码库/缓存。"""
        from prekikoeru.app.diagnostics import collect_environment_report

        try:
            environment = collect_environment_report(self.runtime)
        except Exception as err:  # noqa: BLE001 - 诊断本身不能 500
            environment = f"环境检查失败：{type(err).__name__}: {err}"
        with self._lock:
            counts = counts_of(list(self._tasks.values()))
        return {
            "environment": environment,
            "logs": self.logs(500),
            "counts": counts,
            "output": str(self.runtime.output_dir),
        }

