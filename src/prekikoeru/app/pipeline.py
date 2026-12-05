from __future__ import annotations

import re
import shutil
import threading
import time
from pathlib import Path
from typing import Callable, List, Mapping, Optional, Tuple

from prekikoeru.app.stages.extract import (
    ExtractStage,
    ExtractionCancelled,
    ExtractionFailed,
    PasswordRequired,
)
from prekikoeru.app.stages.rename import RenameResult, RenameStage
from prekikoeru.core.config import AppConfig
from prekikoeru.core.paths import unique_path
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
    PK_NOT_FOUND,
    PK_PASSWORD,
    PasswordRejected,
    SevenZipCancelled,
    SevenZipError,
    SevenZipFailed,
)

UpdateCallback = Optional[Callable[[Task], None]]
ChildCallback = Optional[Callable[[Task, Path], None]]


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
        on_child: ChildCallback = None,
    ):
        self.sevenzip = sevenzip
        self.config = config
        self.password_context = password_context or PasswordContext()
        self.rename_stage = rename_stage
        self.on_update = on_update
        self.on_child = on_child
        self.output_root = Path(config.paths.output)

    def _force_type(self, path: Path) -> bool:
        """mp4/mkv 隐写包：让 7z 用 -t# 按文件头猜类型。"""
        stego = self.config.extraction.stego
        if not stego.enabled:
            return False
        suffix = Path(path).suffix.lower().lstrip(".")
        return bool(suffix) and suffix in {
            str(ext).lower().lstrip(".") for ext in stego.extensions
        }

    def _parallelism(self, prepared: PreparedArchive) -> int:
        """按 strategy/阈值决定单包并行度；对齐旧版“未加密才多进程”。"""
        ext = self.config.extraction
        if ext.max_parallel <= 1 or ext.strategy == "single":
            return 1
        if ext.strategy == "parallel":
            return ext.max_parallel
        info = prepared.info
        files = info.files
        if not files or info.header_encrypted or any(entry.encrypted for entry in files):
            return 1
        total = sum(max(0, entry.size) for entry in files)
        avg_mb = total / len(files) / (1024 * 1024)
        packed = sum(max(0, entry.packed_size or 0) for entry in files)
        ratio = (total / packed * 100.0) if packed > 0 else 0.0
        thresholds = ext.thresholds
        if thresholds.force_parallel_mb > 0 and avg_mb > thresholds.force_parallel_mb:
            return ext.max_parallel
        if avg_mb > thresholds.avg_file_mb and ratio > thresholds.compression_ratio:
            return ext.max_parallel
        return 1

    def run(self, task: Task, cancel: threading.Event) -> None:
        task.stage = Stage.EXTRACT
        task.progress = max(task.progress, 0.01)
        self._update(task)

        prepared: Optional[PreparedArchive] = None
        try:
            prepared = self._probe(task, cancel)
            if prepared is None:
                task.status = TaskStatus.NEEDS_PASSWORD
                task.progress = 0.03
                task.error = TaskError(
                    code=PK_PASSWORD,
                    message="没有匹配的密码，需要补充",
                    stage=Stage.EXTRACT,
                )
                self._update(task)
                return

            task.progress = 0.03
            self._update(task)
            task.archive = prepared.info
            stage = ExtractStage(
                self.sevenzip,
                self.output_root,
                max_parallel=self._parallelism(prepared),
                timeout=None,
                idle_timeout=self.config.extraction.timeout.no_output_seconds,
            )
            pre_files = pre_filter_entries(
                prepared.info.files,
                self.config.filters.pre,
                filter_dirs=self.config.filters.filter_dirs,
                match=self.config.filters.match,
            )
            outcome = stage.run(
                prepared,
                task.id,
                task_name=task.name,
                password_context=self.password_context,
                cancel=cancel,
                on_progress=self._extract_progress_callback(task),
                files=pre_files,
            )
            task.current_file = None
            task.output_root = outcome.output_dir
            task.password = outcome.password
            task.attempts = outcome.attempts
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
            task.error = TaskError(
                code=err.code,
                message=err.message,
                stage=Stage.EXTRACT,
                detail=err.detail,
            )
            self._update(task)
        except ExtractionCancelled as err:
            task.status = TaskStatus.CANCELLED
            task.error = TaskError(
                code=err.code,
                message=err.message,
                stage=Stage.EXTRACT,
                detail=err.detail,
            )
            self._update(task)
        except ExtractionFailed as err:
            task.status = TaskStatus.FAILED
            task.error = TaskError(
                code=err.code,
                message=err.message,
                stage=Stage.EXTRACT,
                detail=err.detail,
            )
            self._update(task)
        except PostProcessError as err:
            task.status = TaskStatus.FAILED
            task.error = TaskError(
                code="PK-2000",
                message=str(err),
                stage=task.stage,
            )
            self._update(task)
        except (SevenZipCancelled, SevenZipError) as err:
            task.status = TaskStatus.CANCELLED if isinstance(err, SevenZipCancelled) else TaskStatus.FAILED
            task.error = TaskError(
                code=getattr(err, "code", PK_CANCELLED),
                message=getattr(err, "message", str(err)),
                stage=Stage.EXTRACT,
                detail=getattr(err, "detail", None),
            )
            self._update(task)
        except OSError as err:
            task.status = TaskStatus.FAILED
            task.error = TaskError(
                code="PK-1201",
                message=f"文件操作失败：{err}",
                stage=Stage.EXTRACT,
                detail=str(err),
            )
            self._update(task)
        finally:
            if prepared is not None:
                prepared.close()

    def _extract_progress_callback(self, task: Task):
        """把 7z 的 0-100% 映射到解压阶段权重（3% → 76%），并节流到 10 Hz。"""
        last = [0.0]

        def on_progress(progress) -> None:
            task.current_file = progress.current_file
            task.speed_bps = int(getattr(progress, "speed_bps", 0) or 0)
            now = time.monotonic()
            if progress.percent < 100 and now - last[0] < 0.1:
                return
            last[0] = now
            percent = max(0, min(100, int(progress.percent)))
            mapped = 0.03 + 0.73 * (percent / 100.0)
            if mapped <= task.progress and percent < 100:
                return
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
                dest = unique_path(merge_root / renamed.new_folder.name)
                shutil.move(str(renamed.new_folder), str(dest))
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
                    target = unique_path(recycle / relative)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(member), str(target))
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
        try:
            return self.sevenzip.prepare(
                source,
                password=None,
                timeout=self.config.extraction.timeout.probe_seconds,
                cancel=cancel,
                force_type=self._force_type(source),
            )
        except PasswordRejected:
            pass
        except SevenZipFailed as err:
            if err.code == "PK-1103":
                raise
            # 其他探测失败交给下面的候选流程再试一次/最终报错
            pass

        candidates = self.password_context.candidates(
            archive_name=source.name,
            task_name=task.name,
            parent_name=source.parent.name if source.parent else "",
        )
        if not candidates:
            return None

        last_error: Optional[SevenZipError] = None
        for candidate in candidates:
            if cancel.is_set():
                raise SevenZipCancelled(PK_CANCELLED, "探测已取消")
            try:
                prepared = self.sevenzip.prepare(
                    source,
                    password=candidate.value,
                    timeout=self.config.extraction.timeout.probe_seconds,
                    cancel=cancel,
                    force_type=self._force_type(source),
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

    def _update(self, task: Task) -> None:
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
