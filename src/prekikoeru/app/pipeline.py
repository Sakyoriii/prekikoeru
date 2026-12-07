from __future__ import annotations

import re
import shutil
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Mapping, Optional, Tuple

from prekikoeru.app.classification import (
    ArchiveClass,
    Classification,
    classify,
    describe,
    mmt_for,
    parallelism_for,
)
from prekikoeru.app.stages.extract import (
    ExtractStage,
    ExtractionCancelled,
    ExtractionFailed,
    PasswordRequired,
)
from prekikoeru.app.stages.rename import RenameResult, RenameStage
from prekikoeru.core.config import PARALLEL_OFF_MB, AppConfig
from prekikoeru.core.encoding import repair_mojibake_tree
from prekikoeru.core.paths import claim_and_move
from prekikoeru.core.passwords import PasswordCandidate, PasswordContext, extract_rj
from prekikoeru.core.postprocess import (
    PostProcessError,
    apply_filter,
    insert_rj,
    merge_tree,
    pre_filter_entries,
    unnest,
)
from prekikoeru.core.scan import (
    archive_members,
    find_archive_children,
    is_confident_archive,
)
from prekikoeru.core.tasks import Stage, Task, TaskError, TaskStatus
from prekikoeru.infra.dlsite.errors import PK_NO_MATCH, RenameError
from prekikoeru.infra.sevenzip.adapter import PreparedArchive, SevenZip
from prekikoeru.infra.sevenzip.errors import (
    PK_CANCELLED,
    PK_DISK_FULL,
    PK_NOT_FOUND,
    PK_PASSWORD,
    PasswordRejected,
    SevenZipCancelled,
    SevenZipError,
    SevenZipFailed,
)

UpdateCallback = Optional[Callable[[Task], None]]
ChildCallback = Optional[Callable[[Task, Path], None]]

# 解压前预留空间时多留的余量：7z 临时文件、目录项、并行任务交叉。
_SPACE_MARGIN = 512 * 1024 * 1024

# 条目并行的触发条件：条目数 ≥ 4 且平均条目大小 ≥ avg_file_mb（默认 4MB）。
# 平均大小统计的是包里所有条目（含封面/说明），所以同时要求条目数下限，
# 避免“几个大文件 + 一堆小文件”被平均值误判。
# 总开关走 core.config.PARALLEL_OFF_MB：把 avg_file_mb 设成 1000000 即恒串行。
MIN_PARALLEL_ENTRIES = 4


@dataclass(frozen=True)
class Schedule:
    """一个包的解压调度结果：给 ExtractStage 的参数 + 给 UI/诊断的理由。"""

    classification: Optional[Classification]
    parallelism: int
    base_parallelism: int
    mmt: Optional[int]
    gate_mode: str
    entries: int
    avg_mb: float
    threshold_mb: float
    note: str

    @property
    def internal_threads(self) -> bool:
        """P=1 但 7z 自己会多线程（MT 包，且没有显式 -mmt=1）。"""
        return (
            self.parallelism <= 1
            and self.classification is not None
            and self.classification.kind is ArchiveClass.MT
            and self.mmt != 1
        )

    def as_operation(self) -> dict:
        data = (
            describe(self.classification)
            if self.classification is not None
            else {
                "class": None,
                "label": "阈值策略",
                "method": None,
                "blocks": None,
                "solid": None,
                "reason": "classification disabled",
            }
        )
        data.update(
            {
                "op": "classify",
                "parallelism": self.parallelism,
                "parallel": self.parallelism > 1,
                "internalThreads": self.internal_threads,
                "entries": self.entries,
                "avgMb": round(self.avg_mb, 2),
                "thresholdMb": self.threshold_mb,
                "minEntries": MIN_PARALLEL_ENTRIES,
                "note": self.note,
            }
        )
        return data


class Pipeline:
    """单任务流水线：probe → extract → postprocess；内层包通过 on_child 交回 TaskManager。"""

    def __init__(
        self,
        sevenzip: SevenZip,
        config: AppConfig,
        *,
        password_context: Optional[PasswordContext] = None,
        rename_stage: Optional[RenameStage] = None,
        on_update: UpdateCallback = None,
        on_milestone: UpdateCallback = None,
        on_child: ChildCallback = None,
        limiter=None,
        gate=None,
        task_workers: Optional[int] = None,
    ):
        self.sevenzip = sevenzip
        self.config = config
        self.password_context = password_context or PasswordContext()
        self.rename_stage = rename_stage
        self.on_update = on_update
        self.on_milestone = on_milestone
        self.on_child = on_child
        self.output_root = Path(config.paths.output)
        # V2.1 调度：M 个全局 7z 许可 + MT/ST/IO 解压门
        self.limiter = limiter
        self.gate = gate
        self.task_workers = max(1, int(task_workers or 2))
        # 大包串行：需求超过当前剩余空间一半的任务一次只跑一个，
        # 避免两个 30GB 任务同时通过检查后一起写满；小包仍可与大包并行。
        self._large_task_lock = threading.Lock()

    def _force_type(self, path: Path) -> bool:
        """mp4/mkv 隐写包：让 7z 用 -t# 按文件头猜类型。"""
        stego = self.config.extraction.stego
        if not stego.enabled:
            return False
        suffix = Path(path).suffix.lower().lstrip(".")
        return bool(suffix) and suffix in {
            str(ext).lower().lstrip(".") for ext in stego.extensions
        }

    def _base_decision(self, prepared: PreparedArchive) -> Tuple[int, int, float, str]:
        """阈值/策略决定的基础并行度；返回 (p_base, 条目数, 平均 MB, 理由)。

        分类开启时它只是“基数”，分类再按 MT/ST/IO 做上限，不会把小包放大。
        """
        ext = self.config.extraction
        info = prepared.info
        files = list(info.files or [])
        entries = len(files)
        total = sum(max(0, entry.size) for entry in files)
        avg_mb = total / entries / (1024 * 1024) if entries else 0.0
        threshold = float(ext.thresholds.avg_file_mb)
        if ext.max_parallel <= 1:
            return 1, entries, avg_mb, "并行解压数 max_parallel=1"
        if ext.strategy == "single":
            return 1, entries, avg_mb, "解压策略为 single"
        if ext.strategy == "parallel":
            return ext.max_parallel, entries, avg_mb, "解压策略为 parallel（强制）"
        if not files:
            return 1, entries, avg_mb, "包内没有条目"
        if info.header_encrypted:
            return 1, entries, avg_mb, "加密头包按整包解压"
        encrypted = any(entry.encrypted for entry in files)
        if encrypted and not ext.parallel_encrypted:
            return 1, entries, avg_mb, "加密包并行已关闭"
        if threshold >= PARALLEL_OFF_MB:
            return 1, entries, avg_mb, "并行解压总开关已关闭"
        if entries < MIN_PARALLEL_ENTRIES:
            return 1, entries, avg_mb, f"条目数 {entries} < {MIN_PARALLEL_ENTRIES}"
        if avg_mb < threshold:
            return 1, entries, avg_mb, f"平均 {avg_mb:.1f}MB < 阈值 {threshold:g}MB"
        suffix = "（加密包，密码已验证后拆分）" if encrypted else ""
        return (
            ext.max_parallel,
            entries,
            avg_mb,
            f"{entries} 条目 · 平均 {avg_mb:.1f}MB ≥ {threshold:g}MB{suffix}",
        )

    def _legacy_parallelism(self, prepared: PreparedArchive) -> int:
        """基础并行度（不含分类上限）。"""
        return self._base_decision(prepared)[0]

    def _schedule_info(self, prepared: PreparedArchive) -> Schedule:
        """完整调度：分类 + 基础并行度 + 上限 + -mmt + 可读理由。"""
        ext = self.config.extraction
        p_base, entries, avg_mb, base_note = self._base_decision(prepared)
        threshold = float(ext.thresholds.avg_file_mb)
        if not ext.classification.enabled:
            return Schedule(
                None, p_base, p_base, None, "st", entries, avg_mb, threshold, base_note
            )
        classification = classify(prepared.info)
        mode = classification.gate_mode
        if mode == "mt" and not ext.classification.mt_exclusive:
            mode = "st"
        parallelism = parallelism_for(
            classification,
            self.config,
            self.task_workers,
            base_parallelism=p_base,
        )
        mmt = mmt_for(classification, self.config)
        if classification.kind is ArchiveClass.MT:
            note = "MT：单进程交给 7z 内部多线程" if mmt != 1 else "MT：单进程且 -mmt=1"
        elif classification.kind is ArchiveClass.ST_SOLID:
            note = "ST-solid：固实包不能按条目拆分"
        elif parallelism > 1:
            note = f"{base_note} · {classification.label} 上限 {parallelism}"
        else:
            note = base_note
        return Schedule(
            classification,
            parallelism,
            p_base,
            mmt,
            mode,
            entries,
            avg_mb,
            threshold,
            note,
        )

    def _schedule(self, prepared: PreparedArchive):
        """兼容旧调用：返回 (classification|None, P, mmt|None, gate mode)。"""
        schedule = self._schedule_info(prepared)
        return (
            schedule.classification,
            schedule.parallelism,
            schedule.mmt,
            schedule.gate_mode,
        )

    def _parallelism(self, prepared: PreparedArchive) -> int:
        """单包并行度；分类开启时来自分类器，否则走阈值策略。"""
        return self._schedule_info(prepared).parallelism

    @staticmethod
    def _human_bytes(size: int) -> str:
        value = float(max(0, size))
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if value < 1024.0 or unit == "TB":
                return f"{value:.1f} {unit}"
            value /= 1024.0
        return f"{value:.1f} TB"

    def _check_output_space(self, task: Task, required: int) -> int:
        """检查输出盘；返回当前 free。调用方负责大包串行。"""
        request = required + _SPACE_MARGIN
        try:
            free = int(shutil.disk_usage(self.output_root).free)
        except OSError:
            # 网络盘/权限异常时不做硬拦截，交给 7z 的实际错误。
            return 0
        if request > free:
            raise ExtractionFailed(
                PK_DISK_FULL,
                "磁盘空间不足：解压需要约 "
                f"{self._human_bytes(request)}，输出盘当前可用 "
                f"{self._human_bytes(free)}。请清理空间或更换输出目录。",
                detail=(
                    f"required={required} free={free} output={self.output_root}"
                ),
            )
        task.operations.append(
            {
                "op": "space_check",
                "required": required,
                "free": free,
                "output": str(self.output_root),
            }
        )
        return free

    @contextmanager
    def _output_space_guard(self, task: Task, files, cancel: threading.Event):
        """解压前检查磁盘；需求超过可用空间一半的大包串行执行。

        不能在任务运行期间长期“预留整个未压缩大小”：随着 7z 写盘，free 会下降，
        固定预留会把 later 的小包误判成 0 可用。这里用大包锁 + 每次实际 free 检查。
        """
        required = sum(max(0, int(getattr(entry, "size", 0) or 0)) for entry in files)
        if required <= 0:
            yield
            return
        try:
            self.output_root.mkdir(parents=True, exist_ok=True)
        except OSError:
            yield
            return
        free = self._check_output_space(task, required)
        if free <= 0:
            yield
            return
        # 需求超过当前剩余空间一半：一次只跑一个，避免两个大包同时通过检查。
        if required * 2 <= free:
            yield
            return
        waited = False
        if not self._large_task_lock.acquire(blocking=False):
            waited = True
            task.current_file = "等待大包磁盘锁"
            self._update(task, force=True)
            while not self._large_task_lock.acquire(timeout=0.2):
                if cancel.is_set():
                    task.current_file = None
                    raise ExtractionCancelled()
        try:
            if waited:
                task.current_file = None
                self._update(task, force=True)
            # 等锁期间磁盘可能又被占用，重新检查一次。
            self._check_output_space(task, required)
            yield
        finally:
            self._large_task_lock.release()

    def run(self, task: Task, cancel: threading.Event) -> None:
        task.status = TaskStatus.PROBING
        task.stage = Stage.PROBE
        task.current_file = None
        task.progress = max(task.progress, 0.01)
        self._update(task, force=True)

        prepared: Optional[PreparedArchive] = None
        try:
            prepared = self._probe(task, cancel)
            if prepared is None:
                task.status = TaskStatus.NEEDS_PASSWORD
                task.stage = Stage.EXTRACT
                task.current_file = None
                task.progress = 0.03
                task.error = TaskError(
                    code=PK_PASSWORD,
                    message="没有匹配的密码，需要补充",
                    stage=Stage.EXTRACT,
                )
                self._update(task, force=True)
                return

            task.status = TaskStatus.EXTRACTING
            task.stage = Stage.EXTRACT
            task.current_file = None
            task.progress = max(task.progress, 0.03)
            self._update(task, force=True)
            task.archive = prepared.info
            schedule = self._schedule_info(prepared)
            # 诊断：为什么并行/不并行，详情页直接读这条记录。
            task.operations.append(schedule.as_operation())
            stage = ExtractStage(
                self.sevenzip,
                self.output_root,
                max_parallel=schedule.parallelism,
                timeout=None,
                idle_timeout=self.config.extraction.timeout.no_output_seconds,
                limiter=self.limiter,
                gate=self.gate,
                mode=schedule.gate_mode,
                mmt=schedule.mmt,
            )
            pre_files = pre_filter_entries(
                prepared.info.files,
                self.config.filters.pre,
                filter_dirs=self.config.filters.filter_dirs,
                match=self.config.filters.match,
            )
            def on_extract_status(label: Optional[str]) -> None:
                task.current_file = label
                self._update(task, force=True)

            with self._output_space_guard(task, pre_files, cancel):
                outcome = stage.run(
                    prepared,
                    task.id,
                    task_name=task.name,
                    password_context=self.password_context,
                    cancel=cancel,
                    on_progress=self._extract_progress_callback(task),
                    on_status=on_extract_status,
                    preferred_password=task.password,
                    files=pre_files,
                )
            task.current_file = None
            task.output_root = outcome.output_dir
            task.password = outcome.password
            task.attempts = outcome.attempts
            # 非日文系统把 Shift-JIS 名字按 GBK 解出来的乱码，落盘后统一修复；
            # 必须在 unnest / 子包扫描 / 改名之前完成。
            try:
                renames = repair_mojibake_tree(task.output_root)
            except OSError:
                renames = []
            for old_path, new_path in renames:
                task.operations.append(
                    {
                        "op": "fix_encoding",
                        "from": str(old_path),
                        "to": str(new_path),
                    }
                )
            # 解压成功后才删原包；子任务的内层包由 after_inner 处理，避免重复。
            if task.merge_into is None and self.config.deletion.after_extract:
                self._cleanup_sources(task, reason="after_extract")
            if task.merge_into is not None:
                self._merge_child(task, cancel)
                task.progress = 1.0
                task.status = TaskStatus.DONE
                task.error = None
                self._update(task)
                return
            task.progress = 0.76
            attention = self._postprocess(task, cancel)
            if attention is not None:
                task.status = TaskStatus.NEEDS_ATTENTION
                task.progress = 0.99
                task.error = attention
            else:
                task.status = TaskStatus.DONE
                task.progress = 1.0
                task.error = None
            self._update(task)
        except PasswordRequired as err:
            task.status = TaskStatus.NEEDS_PASSWORD
            task.current_file = None
            task.error = TaskError(
                code=err.code,
                message=err.message,
                stage=Stage.EXTRACT,
                detail=err.detail,
            )
            self._update(task, force=True)
        except ExtractionCancelled as err:
            task.status = TaskStatus.CANCELLED
            task.current_file = None
            task.error = TaskError(
                code=err.code,
                message=err.message,
                stage=Stage.EXTRACT,
                detail=err.detail,
            )
            self._update(task, force=True)
        except ExtractionFailed as err:
            task.status = TaskStatus.FAILED
            task.current_file = None
            task.error = TaskError(
                code=err.code,
                message=err.message,
                stage=Stage.EXTRACT,
                detail=err.detail,
            )
            self._update(task, force=True)
        except PostProcessError as err:
            task.status = TaskStatus.FAILED
            task.current_file = None
            task.error = TaskError(
                code="PK-2000",
                message=str(err),
                stage=task.stage,
            )
            self._update(task, force=True)
        except (SevenZipCancelled, SevenZipError) as err:
            task.status = TaskStatus.CANCELLED if isinstance(err, SevenZipCancelled) else TaskStatus.FAILED
            task.current_file = None
            task.error = TaskError(
                code=getattr(err, "code", PK_CANCELLED),
                message=getattr(err, "message", str(err)),
                stage=Stage.EXTRACT,
                detail=getattr(err, "detail", None),
            )
            self._update(task, force=True)
        except OSError as err:
            task.status = TaskStatus.FAILED
            task.current_file = None
            task.error = TaskError(
                code="PK-1201",
                message=f"文件操作失败：{err}",
                stage=Stage.EXTRACT,
                detail=str(err),
            )
            self._update(task, force=True)
        finally:
            if prepared is not None:
                prepared.close()

    def _extract_progress_callback(self, task: Task):
        """把 7z 的 0-100% 映射到解压阶段权重（3% → 76%），并节流到 10 Hz。"""
        last = [0.0]

        def on_progress(progress) -> None:
            # 兜底心跳不带文件名；不要用它把 7z 刚报的当前文件清空。
            if progress.current_file:
                task.current_file = progress.current_file
            speed_bps = int(getattr(progress, "speed_bps", 0) or 0)
            if speed_bps > 0:
                task.speed_bps = speed_bps
            percent = max(0, min(100, int(progress.percent)))
            mapped = 0.03 + 0.73 * (percent / 100.0)
            # 先过滤无效/倒退的进度（如 7z 刚启动吐出的 0%），再更新节流时间戳，
            # 避免 0% 误刷 last[0] 把紧随其后的写盘心跳估算进度吞掉。
            if mapped <= task.progress and percent < 100:
                return
            now = time.monotonic()
            if percent < 100 and now - last[0] < 0.1:
                return
            last[0] = now
            task.progress = max(task.progress, mapped)
            self._update(task)

        return on_progress

    def _find_children(self, root: Path, task: Task, cancel: threading.Event) -> List[Path]:
        candidates = find_archive_children(
            root, task.source, blacklist=self.config.blacklist
        )
        confirmed: List[Path] = []
        list_fn = getattr(self.sevenzip, "list", None)
        for path in candidates:
            if is_confident_archive(path) or list_fn is None:
                confirmed.append(path)
                continue
            # 文件头/后缀识别不了的文件：用 7z list 做一次轻量探测，
            # 失败的不生成子任务；黑名单已在扫描阶段排除。
            try:
                list_fn(
                    path,
                    timeout=self.config.extraction.timeout.probe_seconds,
                    cancel=cancel,
                    force_type=self._force_type(path),
                )
            except PasswordRejected:
                confirmed.append(path)
            except SevenZipCancelled:
                raise
            except (SevenZipError, OSError):
                continue
            else:
                confirmed.append(path)
        return confirmed

    def _merge_child(self, task: Task, cancel: threading.Event) -> None:
        """同一作品的内层包：并入父作品目录，避免产生同名重复文件夹。"""
        if task.output_root is None or task.merge_into is None:
            return
        if cancel.is_set():
            raise SevenZipCancelled(PK_CANCELLED, "合并已取消")
        source = unnest(task.output_root)
        task.output_root = source

        task.status = TaskStatus.FILTERING
        task.stage = Stage.FILTER
        self._update(task)
        self._filter(task)

        if cancel.is_set():
            raise SevenZipCancelled(PK_CANCELLED, "合并已取消")
        children = (
            self._find_children(source, task, cancel) if self.on_child is not None else []
        )
        merge_root = Path(task.merge_into)
        merge_root.mkdir(parents=True, exist_ok=True)

        # 内层包名里带 RJ，且和父作品不是同一个号：它是另一个作品，别拍平混在一起，
        # 改成「按自己的 RJ 改名后单独放一个子目录」。
        child_rj = task.rj_override or extract_rj(task.source.name)
        parent_rj = extract_rj(merge_root.name)
        if (
            self.config.renaming.separate_foreign_inner
            and self.rename_stage is not None
            and child_rj
            and child_rj != parent_rj
        ):
            renamed = self.rename_stage.rename_as(source, child_rj)
            if renamed.new_folder is not None:
                dest = claim_and_move(
                    renamed.new_folder, merge_root / renamed.new_folder.name
                )
                task.output_root = dest
                task.operations.append(
                    {"op": "merge_child", "from": str(source), "to": str(dest)}
                )
                if self.on_child is not None:
                    for child in children:
                        try:
                            self.on_child(task, dest / child.relative_to(source))
                        except ValueError:
                            self.on_child(task, child)
                return

        moved = merge_tree(source, merge_root)
        task.output_root = merge_root
        task.operations.append(
            {"op": "merge_child", "from": str(source), "to": str(merge_root)}
        )

        if self.config.deletion.after_inner:
            self._cleanup_sources(task, only_under=merge_root, reason="after_inner")

        if self.on_child is not None:
            for child in children:
                new_child = child
                for old, destination in moved.items():
                    try:
                        relative = child.relative_to(old)
                    except ValueError:
                        continue
                    new_child = destination / relative
                    break
                self.on_child(task, new_child)

    def _cleanup_sources(
        self,
        task: Task,
        *,
        only_under: Optional[Path] = None,
        reason: str,
    ) -> None:
        """按 deletion.mode 清理源包/内层包；recycle 模式必须进回收站。"""
        mode = self.config.deletion.mode
        if mode == "keep":
            return
        if mode == "recycle" and not str(self.config.paths.recycle or "").strip():
            task.operations.append(
                {"op": "warning", "stage": reason, "message": "回收站为空，跳过删除"}
            )
            return
        root = Path(only_under).resolve() if only_under is not None else None
        output_root = Path(self.config.paths.output).resolve()
        for member in archive_members(task.source):
            try:
                if not member.exists():
                    continue
                resolved = member.resolve()
                if root is not None and resolved != root and root not in resolved.parents:
                    continue
                moved_to: Optional[str] = None
                if mode == "recycle":
                    recycle = Path(self.config.paths.recycle)
                    recycle.mkdir(parents=True, exist_ok=True)
                    relative = Path(member.name)
                    try:
                        relative = resolved.relative_to(output_root)
                    except (OSError, ValueError):
                        pass
                    (recycle / relative).parent.mkdir(parents=True, exist_ok=True)
                    target = claim_and_move(member, recycle / relative)
                    moved_to = str(target)
                else:
                    member.unlink()
                task.operations.append(
                    {
                        "op": "discard_source",
                        "reason": reason,
                        "mode": mode,
                        "path": str(member),
                        "moved_to": moved_to,
                    }
                )
            except OSError as err:
                task.operations.append(
                    {"op": "warning", "stage": reason, "message": str(err)}
                )

    def _postprocess(self, task: Task, cancel: threading.Event) -> Optional[TaskError]:
        if task.output_root is None:
            raise PostProcessError("解压结果路径为空")
        if cancel.is_set():
            raise SevenZipCancelled(PK_CANCELLED, "后处理已取消")

        task.status = TaskStatus.UNNESTING
        task.stage = Stage.UNNEST
        task.progress = 0.78
        self._update(task)
        old_root = task.output_root
        task.output_root = unnest(task.output_root)
        task.progress = 0.80
        task.operations.append(
            {"op": "unnest", "from": str(old_root), "to": str(task.output_root)}
        )

        if cancel.is_set():
            raise SevenZipCancelled(PK_CANCELLED, "后处理已取消")
        task.status = TaskStatus.INSERT_RJ
        task.stage = Stage.INSERT_RJ
        task.progress = 0.81
        self._update(task)
        rjcode = (
            extract_rj(task.source.name)
            or extract_rj(task.name)
            or extract_rj(task.source.parent.name if task.source.parent else "")
        )
        if rjcode:
            old_root = task.output_root
            task.output_root = insert_rj(task.output_root, rjcode)
            if task.output_root != old_root:
                task.operations.append(
                    {"op": "insert_rj", "from": str(old_root), "to": str(task.output_root)}
                )
        task.progress = 0.82

        if cancel.is_set():
            raise SevenZipCancelled(PK_CANCELLED, "后处理已取消")
        task.status = TaskStatus.FILTERING
        task.stage = Stage.FILTER
        task.progress = 0.84
        self._update(task)
        self._filter(task)
        task.progress = 0.87

        if cancel.is_set():
            raise SevenZipCancelled(PK_CANCELLED, "后处理已取消")
        task.status = TaskStatus.SCANNING
        task.stage = Stage.SCAN
        task.progress = 0.90
        self._update(task)
        children = []
        if self.on_child is not None and task.output_root is not None:
            children = self._find_children(task.output_root, task, cancel)
            for child in children:
                task.operations.append({"op": "nested", "path": str(child)})
        task.progress = 0.93

        attention = self._rename(task, cancel, children)

        # 父任务一旦失败/需关注，整条链终止：不再提交子包，避免子包成功把
        # 父任务状态覆盖成 done。任务管理器随后会继续下一条顶层任务。
        # 缺 RJ（查不到作品）不是失败：解压结果照常成立，子包也继续处理，
        # 只是任务标「需关注 / 待补 RJ」，等用户补号后只重跑改名。
        no_match = attention is not None and attention.code == PK_NO_MATCH
        if attention is not None and not no_match:
            if children:
                task.operations.append(
                    {
                        "op": "warning",
                        "stage": "scan",
                        "message": f"父任务异常，未提交 {len(children)} 个子包",
                    }
                )
            return attention

        if self.on_child is not None:
            for child in children:
                self.on_child(task, child)
        return attention

    def _rename(
        self,
        task: Task,
        cancel: threading.Event,
        children: List[Path],
        *,
        overrides: Optional[Mapping[Path, str]] = None,
    ) -> Optional[TaskError]:
        if self.rename_stage is None or task.output_root is None:
            return None
        if cancel.is_set():
            raise SevenZipCancelled(PK_CANCELLED, "后处理已取消")
        task.status = TaskStatus.RENAMING
        task.stage = Stage.RENAME
        task.progress = 0.94
        self._update(task)

        old_root = task.output_root
        # 用户补的 RJ 优先：添加后就能补，不必等改名失败
        effective = dict(overrides or {})
        if task.rj_override:
            effective[old_root] = task.rj_override
        outcome = self.rename_stage.run(old_root, cancel=cancel, overrides=effective)
        if outcome.cancelled or cancel.is_set():
            task.status = TaskStatus.CANCELLED
            raise SevenZipCancelled(PK_CANCELLED, "重命名已取消")

        if not outcome.results:
            # 目录名里没有 RJ：先看用户补的号 / 内层压缩包名里的号（origin/RJxxxxx.zi），
            # 多个候选就留给用户选；都没有就标「待补 RJ」。
            target: Optional[Path] = None
            rj_value: Optional[str] = None
            for path, rjcode in effective.items():
                if Path(path).exists():
                    target, rj_value = Path(path), rjcode
                    break
            if rj_value is None:
                candidates = {extract_rj(child.name) for child in children}
                candidates.discard(None)
                if not candidates:
                    # 有些改名包把 RJ 前缀也去了（01723714.7zkkk / 01723714.7z.001），
                    # 没有别的 RJ 时把 8 位数字补回 RJ 前缀。
                    digits = set()
                    for name in [old_root.name, *(child.name for child in children)]:
                        digits.update(re.findall(r"(?<!\d)(0\d{7})(?!\d)", name))
                    if len(digits) == 1:
                        candidates.add("RJ" + digits.pop())
                if len(candidates) == 1:
                    rj_value = candidates.pop()
                    target = old_root
                elif len(candidates) > 1:
                    # 多个候选时，优先用和外层目录数字对得上的那个（外层是主作品号）
                    root_digits = set(re.findall(r"(?<!\d)(0\d{7})(?!\d)", old_root.name))
                    matched = {rj for rj in candidates if rj[2:] in root_digits}
                    if len(matched) == 1:
                        rj_value = matched.pop()
                        target = old_root
                    else:
                        task.rj_candidates = sorted(candidates)
            if rj_value is not None and target is not None:
                result = self.rename_stage.rename_as(target, rj_value)
                outcome.results.append(result)
                if result.new_folder is not None and target == old_root:
                    outcome.new_root = result.new_folder
            else:
                outcome.results.append(
                    RenameResult(
                        rjcode="",
                        folder=old_root,
                        status="failed",
                        code=PK_NO_MATCH,
                        message=(
                            "包内匹配到多个 RJ，请选择或手动填写"
                            if task.rj_candidates
                            else "目录名里没有可识别的 RJ"
                        ),
                    )
                )

        new_root = outcome.new_root or old_root
        if new_root != old_root:
            task.output_root = new_root
            task.operations.append(
                {"op": "rename_root", "from": str(old_root), "to": str(new_root)}
            )
        mappings = [
            (item.folder, item.new_folder)
            for item in outcome.results
            if item.new_folder is not None and item.new_folder != item.folder
        ]
        children[:] = [_remap_child(child, mappings) for child in children]

        for item in outcome.results:
            task.operations.append(
                {
                    "op": "rename",
                    "rjcode": item.rjcode,
                    "from": str(item.folder),
                    "to": str(item.new_folder) if item.new_folder else None,
                    "status": item.status,
                    "message": item.message,
                }
            )
        for warning in outcome.warnings:
            task.operations.append({"op": "warning", "stage": "rename", "message": warning})
        task.progress = 0.99

        failure = outcome.first_failure()
        if failure is None:
            task.rj_candidates = []
            return None
        return TaskError(
            code=failure.code or RenameError.code,
            message=failure.message or "重命名失败，已保留原名",
            stage=Stage.RENAME,
            detail=str(failure.folder),
        )

    def retry_rename(
        self,
        task: Task,
        rjcode: str,
        cancel: Optional[threading.Event] = None,
    ) -> Optional[TaskError]:
        """用户补了 RJ 后只重跑改名：复用已解压目录，不重新解压。

        失败过的那一层目录用新 RJ 查元数据，其它作品目录仍按原 RJ 处理。
        """
        if self.rename_stage is None or task.output_root is None:
            return TaskError(RenameError.code, "没有可重命名的输出目录", stage=Stage.RENAME)
        root = Path(task.output_root)
        folder = Path(task.error.detail) if task.error and task.error.detail else root
        if not folder.exists():
            folder = root
        if not folder.exists():
            return TaskError(RenameError.code, "输出目录不存在，无法重命名", stage=Stage.RENAME)
        return self._rename(
            task,
            cancel or threading.Event(),
            [],
            overrides={folder: rjcode},
        )

    def _filter(self, task: Task) -> None:
        mode = self.config.deletion.mode
        if mode == "keep" or not self.config.filters.post:
            return
        if task.output_root is None:
            raise PostProcessError("过滤结果路径为空")
        logical = mode == "recycle"
        recycle = Path(self.config.paths.recycle) if logical else None
        hits = apply_filter(
            task.output_root,
            self.config.filters.post,
            filter_dirs=self.config.filters.filter_dirs,
            recycle_root=recycle,
            logical=logical,
            match=self.config.filters.match,
        )
        for hit in hits:
            task.operations.append(
                {
                    "op": "filter",
                    "rule": hit.rule,
                    "path": str(hit.path),
                    "moved_to": str(hit.moved_to) if hit.moved_to else None,
                }
            )

    def _probe(self, task: Task, cancel: threading.Event) -> Optional[PreparedArchive]:
        source = task.source
        force_type = self._force_type(source)
        timeout = self.config.extraction.timeout.probe_seconds
        candidates = self.password_context.candidates(
            archive_name=source.name,
            task_name=task.name,
            parent_name=source.parent.name if source.parent else "",
        )
        total_candidates = len(candidates)

        def report_probe_attempt(candidate_index: int) -> None:
            if total_candidates <= 0:
                return
            task.current_file = f"试密码 {candidate_index}/{total_candidates}"
            # 在探测阶段（1% → 2.9%）给出微推进，避免加密头多密码试错时看起来死卡 1%
            task.progress = max(
                task.progress,
                min(0.029, 0.01 + 0.019 * (candidate_index / total_candidates)),
            )
            self._update(task, force=True)

        prepare_batch = getattr(self.sevenzip, "prepare_with_passwords", None)
        if callable(prepare_batch):
            passwords: List[Optional[str]] = [None, *(c.value for c in candidates)]

            def on_attempt(idx: int, _total: int, password: Optional[str]) -> None:
                if password is not None:
                    report_probe_attempt(idx - 1)

            try:
                prepared, matched_password = prepare_batch(
                    source,
                    passwords,
                    timeout=timeout,
                    cancel=cancel,
                    force_type=force_type,
                    on_attempt=on_attempt,
                )
            except PasswordRejected:
                return None
            except SevenZipCancelled:
                raise
            except SevenZipFailed as err:
                if err.code == PK_PASSWORD:
                    return None
                raise

            if matched_password is not None:
                matched = next(
                    (c for c in candidates if c.value == matched_password), None
                )
                if matched is not None:
                    self._remember_probe_candidate(task, matched)
            return prepared

        try:
            return self.sevenzip.prepare(
                source,
                password=None,
                timeout=timeout,
                cancel=cancel,
                force_type=force_type,
            )
        except PasswordRejected:
            pass
        except SevenZipFailed as err:
            if err.code == "PK-1103":
                raise
            # 其他探测失败交给下面的候选流程再试一次/最终报错
            pass

        if not candidates:
            return None

        last_error: Optional[SevenZipError] = None
        for idx, candidate in enumerate(candidates, 1):
            if cancel.is_set():
                raise SevenZipCancelled(PK_CANCELLED, "探测已取消")
            report_probe_attempt(idx)
            try:
                prepared = self.sevenzip.prepare(
                    source,
                    password=candidate.value,
                    timeout=timeout,
                    cancel=cancel,
                    force_type=force_type,
                )
                self._remember_probe_candidate(task, candidate)
                return prepared
            except PasswordRejected as err:
                last_error = err
                continue
            except SevenZipCancelled:
                raise
            except SevenZipFailed as err:
                last_error = err
                continue

        if last_error is not None and last_error.code != PK_PASSWORD:
            raise last_error
        return None

    @staticmethod
    def _remember_probe_candidate(task: Task, candidate: PasswordCandidate) -> None:
        # 记录到任务上便于 UI 展示；真正命中统计在成功解压后由 ExtractStage 处理
        task.password = candidate.value

    def _update(self, task: Task, *, force: bool = False) -> None:
        if force and self.on_milestone is not None:
            self.on_milestone(task)
            return
        if self.on_update is not None:
            self.on_update(task)


def _remap_child(child: Path, mappings: List[Tuple[Path, Path]]) -> Path:
    """作品目录改名后，把已发现的内层包路径映射到新目录下（最长前缀优先）。"""
    for old_folder, new_folder in sorted(mappings, key=lambda pair: len(str(pair[0])), reverse=True):
        try:
            return new_folder / child.relative_to(old_folder)
        except ValueError:
            continue
    return child
