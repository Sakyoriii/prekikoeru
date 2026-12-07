from __future__ import annotations

import errno
import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, List, Optional, Sequence

from prekikoeru.core.models import ArchiveEntry, ArchiveInfo
from prekikoeru.core.passwords import PasswordCandidate, PasswordContext
from prekikoeru.core.paths import (
    archive_output_name,
    claim_and_replace,
    ensure_empty_dir,
    sanitize_filename,
)
from prekikoeru.core.scan import archive_disk_size
from prekikoeru.infra.sevenzip.adapter import ExtractResult, PreparedArchive, SevenZip
from prekikoeru.infra.sevenzip.errors import (
    PK_CANCELLED,
    PK_CORRUPT,
    PK_DISK_FULL,
    PK_PASSWORD,
    PK_VOLUME_INCOMPLETE,
    PasswordRejected,
    SevenZipCancelled,
    SevenZipError,
    SevenZipFailed,
)
from prekikoeru.infra.sevenzip.progress import ExtractProgress
from prekikoeru.infra.sevenzip.speed import ProcessIoSampler


class ExtractStageError(Exception):
    def __init__(self, code: str, message: str, *, detail: Optional[str] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail


class PasswordRequired(ExtractStageError):
    def __init__(self, tried: int, detail: Optional[str] = None):
        super().__init__(
            PK_PASSWORD,
            "没有匹配的解压密码，需要补充",
            detail=detail or f"tried={tried}",
        )
        self.tried = tried


class ExtractionFailed(ExtractStageError):
    pass


class ExtractionCancelled(ExtractStageError):
    def __init__(self, detail: Optional[str] = None):
        super().__init__(PK_CANCELLED, "解压已取消", detail=detail)


@dataclass
class ExtractOutcome:
    output_dir: Path
    password: Optional[str]
    candidate: Optional[PasswordCandidate]
    entries: int
    bytes: int
    attempts: int


ProgressSink = Optional[Callable[[ExtractProgress], None]]


def _speed_sink(sink: ProgressSink, sampler: ProcessIoSampler) -> ProgressSink:
    """把采样到的真实写盘速度塞进每一条进度事件。"""
    if sink is None:
        return None

    def forward(progress: ExtractProgress) -> None:
        sink(replace(progress, speed_bps=sampler.bytes_per_second()))

    return forward


class _CombinedCancel:
    """合并外部取消与并行组首错中止信号：任一置位即中断在途/排队子进程。"""

    def __init__(self, primary: Optional[threading.Event], abort: threading.Event):
        self._primary = primary
        self._abort = abort

    def is_set(self) -> bool:
        return self._abort.is_set() or (
            self._primary is not None and self._primary.is_set()
        )


class ExtractStage:
    """测试即执行：先解最小加密文件，成功即保留并续解其余条目。"""

    def __init__(
        self,
        sevenzip: SevenZip,
        output_root: Path,
        *,
        max_parallel: int = 4,
        timeout: Optional[float] = None,
        idle_timeout: Optional[float] = 600.0,
        limiter=None,
        gate=None,
        mode: str = "st",
        mmt: Optional[int] = None,
    ):
        self.sevenzip = sevenzip
        self.output_root = Path(output_root)
        self.max_parallel = max(1, max_parallel)
        self.timeout = timeout
        self.idle_timeout = idle_timeout
        # 全局 7z 许可与分类解压门；None 时退化为旧的「只靠 max_parallel」。
        self.limiter = limiter
        self.gate = gate
        self.mode = mode
        self.mmt = mmt

    def run(
        self,
        prepared: PreparedArchive,
        task_id: str,
        *,
        output_name: Optional[str] = None,
        task_name: str = "",
        parent_name: str = "",
        password_context: Optional[PasswordContext] = None,
        cancel: Optional[threading.Event] = None,
        on_progress: ProgressSink = None,
        on_status: Optional[Callable[[Optional[str]], None]] = None,
        preferred_password: Optional[str] = None,
        files: Optional[Sequence[ArchiveEntry]] = None,
    ) -> ExtractOutcome:
        info = prepared.info
        source_files = list(files) if files is not None else list(info.files)
        encrypted = [entry for entry in source_files if entry.encrypted]
        base_name = output_name or archive_output_name(
            (info.path or prepared.path).name
        )
        base_name = sanitize_filename(base_name)

        self.output_root.mkdir(parents=True, exist_ok=True)
        if not source_files:
            # 前置过滤把条目全筛掉了：保留一个空输出目录，不启动 7z。
            attempt_dir = ensure_empty_dir(self.output_root / f".{task_id}.attempt-1")
            final_dir = claim_and_replace(attempt_dir, self.output_root / base_name)
            return ExtractOutcome(
                output_dir=final_dir,
                password=None,
                candidate=None,
                entries=0,
                bytes=0,
                attempts=1,
            )

        context = password_context or PasswordContext()
        verify_files = source_files
        # 解压门只包实际解压段：probe/后处理/改名的锁顺序保持在门外。
        def _gate_wait(waiting: bool) -> None:
            if on_status is not None:
                on_status("等待并发槽" if waiting else None)

        gate_holder = (
            self.gate.hold(self.mode, cancel, on_wait=_gate_wait)
            if self.gate is not None
            else None
        )
        if gate_holder is not None:
            gate_holder.__enter__()
        try:
            return self._run_with_gate(
                prepared,
                source_files=source_files,
                verify_files=verify_files,
                encrypted=encrypted,
                base_name=base_name,
                context=context,
                task_id=task_id,
                task_name=task_name,
                parent_name=parent_name,
                cancel=cancel,
                on_progress=on_progress,
                on_status=on_status,
                preferred_password=preferred_password,
            )
        except (SevenZipCancelled,):
            raise
        finally:
            if gate_holder is not None:
                gate_holder.__exit__(None, None, None)

    def _run_with_gate(
        self,
        prepared: PreparedArchive,
        *,
        source_files,
        verify_files,
        encrypted,
        base_name: str,
        context: PasswordContext,
        task_id: str,
        task_name: str,
        parent_name: str,
        cancel,
        on_progress: ProgressSink,
        on_status: Optional[Callable[[Optional[str]], None]] = None,
        preferred_password: Optional[str] = None,
    ) -> ExtractOutcome:
        if prepared.force_type:
            entry = self._stego_entry(source_files)
            verify_files = [entry] if entry is not None else []
        if not encrypted:
            candidates: List[Optional[PasswordCandidate]] = [None]
        else:
            candidates = list(
                context.candidates(
                    archive_name=(prepared.info.path or prepared.path).name,
                    task_name=task_name,
                    parent_name=parent_name,
                    inner_names=[entry.path for entry in source_files],
                )
            )
            if preferred_password:
                hit = next(
                    (c for c in candidates if c is not None and c.value == preferred_password),
                    None,
                )
                if hit is not None:
                    candidates = [hit, *(c for c in candidates if c is not hit)]
                else:
                    candidates.insert(0, PasswordCandidate(value=preferred_password, source="probe"))
            if not candidates:
                raise PasswordRequired(0, "没有可用候选密码")

        sampler = ProcessIoSampler(interval=0.2).start()
        progress_sink = _speed_sink(on_progress, sampler)
        # 7z 在重定向到管道时可能把 `\r` 进度攒到缓冲区满才吐出来；
        # 用进程真实写盘字节做一个低频兜底，保证分卷/大包在 UI 上也会走。
        fallback_total = (
            int(getattr(prepared.info, "total_size", 0) or 0)
            or archive_disk_size(prepared.info.path or prepared.path)
        )
        heartbeat_stop, heartbeat = self._start_progress_heartbeat(
            sampler,
            verify_files,
            progress_sink,
            fallback_total=fallback_total,
        )
        try:
            return self._run_candidates(
                prepared,
                candidates=candidates,
                base_name=base_name,
                files=source_files,
                verify_files=verify_files,
                encrypted=encrypted,
                context=context,
                task_id=task_id,
                cancel=cancel,
                on_progress=progress_sink,
                on_status=on_status,
                on_spawn=sampler.add,
                on_exit=sampler.finish,
                sampler=sampler,
                preverified_first=bool(preferred_password),
            )
        finally:
            if heartbeat_stop is not None:
                heartbeat_stop.set()
            if heartbeat is not None:
                heartbeat.join(timeout=1.0)
            sampler.stop()

    @staticmethod
    def _start_progress_heartbeat(sampler, files, sink, *, fallback_total: int = 0):
        """按 7z 实际写盘字节估算进度；只在 7z 的百分比迟迟不来时兜底。"""
        total = sum(max(0, int(getattr(entry, "size", 0) or 0)) for entry in files)
        if total <= 0 and files:
            total = max(0, int(fallback_total or 0))
        if sink is None or total <= 0:
            return None, None
        stop = threading.Event()

        def loop() -> None:
            last = 0
            seen_gen = getattr(sampler, "generation", 0)
            while not stop.wait(0.25):
                current_gen = getattr(sampler, "generation", 0)
                if current_gen != seen_gen:
                    seen_gen = current_gen
                    last = 0
                try:
                    written = sampler.total_bytes()
                except (OSError, ValueError):
                    continue
                if written <= 0:
                    continue
                percent = min(99, int(written * 100 / total))
                if percent <= last:
                    continue
                last = percent
                sink(
                    ExtractProgress(
                        percent=percent,
                        current_file=None,
                        message="按写盘字节估算",
                    )
                )

        thread = threading.Thread(
            target=loop, name="extract-progress-heartbeat", daemon=True
        )
        thread.start()
        return stop, thread

    @staticmethod
    def _stego_entry(files: Sequence[ArchiveEntry]) -> Optional[ArchiveEntry]:
        """视频隐写包里的实际压缩包流：旧版固定取 2.zip，这里优先同名并兼容常见后缀。"""
        by_name = {entry.path.lower(): entry for entry in files}
        for name in ("2.zip", "2.7z", "2.rar"):
            if name in by_name:
                return by_name[name]
        for entry in files:
            if entry.path.lower().endswith((".zip", ".7z", ".rar", ".tar", ".gz", ".bz2", ".xz")):
                return entry
        return None

    def _run_candidates(
        self,
        prepared: PreparedArchive,
        *,
        candidates,
        base_name: str,
        files,
        verify_files,
        encrypted,
        context: PasswordContext,
        task_id: str,
        cancel,
        on_progress: ProgressSink,
        on_status: Optional[Callable[[Optional[str]], None]] = None,
        on_spawn,
        on_exit=None,
        sampler: Optional[ProcessIoSampler] = None,
        preverified_first: bool = False,
    ) -> ExtractOutcome:
        last_error: Optional[Exception] = None
        total_candidates = len(candidates)
        for index, candidate in enumerate(candidates, 1):
            if cancel is not None and cancel.is_set():
                raise ExtractionCancelled()
            password = candidate.value if candidate is not None else None
            if (
                on_status is not None
                and encrypted
                and total_candidates > 1
                and not (preverified_first and index == 1)
            ):
                on_status(f"试密码 {index}/{total_candidates}")
            attempt_dir = ensure_empty_dir(self.output_root / f".{task_id}.attempt-{index}")
            try:
                self._extract_candidate(
                    prepared,
                    attempt_dir,
                    password=password,
                    encrypted=bool(encrypted),
                    cancel=cancel,
                    on_progress=on_progress,
                    on_status=on_status,
                    on_spawn=on_spawn,
                    on_exit=on_exit,
                    files=files,
                )
                self._verify(attempt_dir, verify_files)
                final_dir = claim_and_replace(attempt_dir, self.output_root / base_name)
                if candidate is not None:
                    context.record_success(candidate)
                return ExtractOutcome(
                    output_dir=final_dir,
                    password=password,
                    candidate=candidate,
                    entries=len(verify_files),
                    bytes=sum(entry.size for entry in verify_files),
                    attempts=index,
                )
            except PasswordRejected as err:
                last_error = err
                if sampler is not None:
                    sampler.reset()
                self._cleanup(attempt_dir)
                continue
            except SevenZipCancelled:
                self._cleanup(attempt_dir)
                raise ExtractionCancelled()
            except SevenZipError as err:
                self._cleanup(attempt_dir)
                raise ExtractionFailed(err.code, err.message, detail=err.detail) from err
            except OSError as err:
                full = err.errno == errno.ENOSPC
                locked = getattr(err, "winerror", None) in (5, 32) or err.errno in (
                    errno.EACCES,
                    errno.EPERM,
                )
                # 权限/占用类失败保留 attempt 目录，便于排查或人工恢复；
                # 其它 OSError 仍然清掉，避免输出根目录留下多余文件。
                if not full and not locked:
                    self._cleanup(attempt_dir)
                detail = str(err)
                if locked:
                    detail = f"{err}（临时目录已保留：{attempt_dir}）"
                raise ExtractionFailed(
                    PK_DISK_FULL if full else PK_CORRUPT,
                    (
                        f"磁盘空间不足，写入解压结果失败：{err}"
                        if full
                        else f"解压结果处理失败：{err}"
                    ),
                    detail=detail,
                ) from err

        raise PasswordRequired(len(candidates), detail=str(last_error) if last_error else None)

    def _extract(self, archive, dest, **kwargs):
        """所有 7z 解压都从这里走：先过全局许可，再交给适配器。

        probe 的 `7z l` 不走这里，也不占全局许可。
        """
        cancel = kwargs.get("cancel")
        if self.mmt is not None:
            kwargs.setdefault("mmt", self.mmt)
        if self.limiter is None:
            return self.sevenzip.extract(archive, dest, **kwargs)
        with self.limiter.slot(cancel):
            return self.sevenzip.extract(archive, dest, **kwargs)

    def _extract_candidate(
        self,
        prepared: PreparedArchive,
        attempt_dir: Path,
        *,
        password: Optional[str],
        encrypted: bool,
        cancel: Optional[threading.Event],
        on_progress: ProgressSink,
        on_status: Optional[Callable[[Optional[str]], None]] = None,
        on_spawn=None,
        on_exit=None,
        files: Optional[Sequence[ArchiveEntry]] = None,
    ) -> None:
        info = prepared.info
        files = list(files) if files is not None else info.files
        selected = None if len(files) == len(info.files) else [entry.path for entry in files]
        if prepared.force_type:
            # 视频隐写包与旧版一致：用 -t# 取出里面的压缩包流（通常 2.zip），
            # 不把视频流 "1" 当成解压结果；内层包交给子任务继续解。
            entry = self._stego_entry(files)
            if entry is None:
                return
            self._extract(
                prepared.path,
                attempt_dir,
                password=password,
                entries=[entry.path],
                on_progress=on_progress,
                cancel=cancel,
                timeout=self.timeout,
                idle_timeout=self.idle_timeout,
                password_attempt=encrypted,
                codepage=prepared.info.codepage,
                on_spawn=on_spawn,
                on_exit=on_exit,
                force_type=True,
            )
            return
        if info.solid or len(files) <= 1:
            self._extract(
                prepared.path,
                attempt_dir,
                password=password,
                entries=selected,
                on_progress=on_progress,
                cancel=cancel,
                timeout=self.timeout,
                idle_timeout=self.idle_timeout,
                password_attempt=encrypted,
                codepage=prepared.info.codepage,
                on_spawn=on_spawn,
                on_exit=on_exit,
            )
            return
        if not encrypted:
            # 未加密包按阈值拆条目多进程；加密包仍由下面的“先试最小文件”逻辑处理。
            if self.max_parallel > 1 and len(files) > 1:
                self._extract_parallel(
                    prepared,
                    attempt_dir,
                    [entry.path for entry in files],
                    None,
                    cancel,
                    on_progress,
                    on_spawn,
                    files,
                    password_attempt=False,
                    on_exit=on_exit,
                )
            else:
                self._extract(
                    prepared.path,
                    attempt_dir,
                    password=None,
                    entries=selected,
                    on_progress=on_progress,
                    cancel=cancel,
                    timeout=self.timeout,
                    idle_timeout=self.idle_timeout,
                    password_attempt=False,
                    codepage=prepared.info.codepage,
                    on_spawn=on_spawn,
                    on_exit=on_exit,
                )
            return

        encrypted_files = [entry for entry in files if entry.encrypted]
        test_entry = (
            min(encrypted_files, key=lambda entry: entry.size)
            if encrypted_files
            else files[0]
        )
        self._extract(
            prepared.path,
            attempt_dir,
            password=password,
            entries=[test_entry.path],
            on_progress=None,
            cancel=cancel,
            timeout=self.timeout,
            idle_timeout=self.idle_timeout,
            password_attempt=True,
            codepage=prepared.info.codepage,
            on_spawn=on_spawn,
            on_exit=on_exit,
        )

        rest = [entry.path for entry in files if entry.path != test_entry.path]
        if on_status is not None:
            on_status(None)
        if not rest:
            return
        if self.max_parallel > 1 and len(rest) > 1:
            self._extract_parallel(
                prepared,
                attempt_dir,
                rest,
                password,
                cancel,
                on_progress,
                on_spawn,
                files,
                on_exit=on_exit,
            )
        else:
            self._extract(
                prepared.path,
                attempt_dir,
                password=password,
                entries=rest,
                on_progress=on_progress,
                cancel=cancel,
                timeout=self.timeout,
                idle_timeout=self.idle_timeout,
                password_attempt=True,
                codepage=prepared.info.codepage,
                on_spawn=on_spawn,
                on_exit=on_exit,
            )

    def _extract_parallel(
        self,
        prepared: PreparedArchive,
        attempt_dir: Path,
        entries: Sequence[str],
        password: Optional[str],
        cancel: Optional[threading.Event],
        on_progress: ProgressSink,
        on_spawn=None,
        files: Optional[Sequence[ArchiveEntry]] = None,
        password_attempt: bool = True,
        on_exit=None,
    ) -> None:
        lock = threading.Lock()
        source_files = list(files) if files is not None else prepared.info.files
        entry_sizes = {entry.path: max(0, entry.size) for entry in source_files}
        total_bytes = sum(entry_sizes.get(entry, 0) for entry in entries) or 1
        percent_by_entry = {entry: 0.0 for entry in entries}

        def sink_for(entry: str):
            def sink(progress: ExtractProgress) -> None:
                if on_progress is None:
                    return
                with lock:
                    percent_by_entry[entry] = max(
                        percent_by_entry[entry], float(progress.percent)
                    )
                    weighted = sum(
                        percent_by_entry[item] / 100.0 * entry_sizes.get(item, 0)
                        for item in entries
                    )
                on_progress(
                    ExtractProgress(
                        percent=int(weighted / total_bytes * 100),
                        current_file=progress.current_file,
                        message=progress.message,
                        raw=progress.raw,
                    )
                )

            return sink

        abort = threading.Event()
        stop = _CombinedCancel(cancel, abort)

        def one(entry: str) -> Optional[ExtractResult]:
            if cancel is not None and cancel.is_set():
                raise SevenZipCancelled("PK-1901", "解压已取消")
            if abort.is_set():
                return None
            return self._extract(
                prepared.path,
                attempt_dir,
                password=password,
                entries=[entry],
                on_progress=sink_for(entry),
                cancel=stop,
                timeout=self.timeout,
                idle_timeout=self.idle_timeout,
                password_attempt=password_attempt,
                codepage=prepared.info.codepage,
                on_spawn=on_spawn,
                on_exit=on_exit,
            )

        first_error: Optional[Exception] = None
        failed_entry: Optional[str] = None
        with ThreadPoolExecutor(max_workers=self.max_parallel) as pool:
            futures = {pool.submit(one, entry): entry for entry in entries}
            for future in as_completed(futures):
                if future.cancelled():
                    continue
                try:
                    future.result()
                except Exception as err:  # noqa: BLE001 - 首错立刻止损，不跑剩余条目
                    entry_name = futures[future]
                    if (
                        cancel is not None
                        and cancel.is_set()
                        and isinstance(err, SevenZipCancelled)
                    ):
                        first_error = err
                        failed_entry = entry_name
                    elif first_error is None and not (
                        abort.is_set() and isinstance(err, SevenZipCancelled)
                    ):
                        first_error = err
                        failed_entry = entry_name
                    abort.set()
                    for pending in futures:
                        pending.cancel()
        if cancel is not None and cancel.is_set():
            raise SevenZipCancelled("PK-1901", "解压已取消")
        if first_error is not None:
            if isinstance(first_error, SevenZipError):
                if failed_entry and not isinstance(
                    first_error, (PasswordRejected, SevenZipCancelled)
                ):
                    if failed_entry not in first_error.message:
                        first_error.message = f"{first_error.message}（条目：{failed_entry}）"
                        first_error.args = (first_error.message,)
                raise first_error
            label = f"（条目：{failed_entry}）" if failed_entry else ""
            raise ExtractionFailed(
                PK_CORRUPT, f"并行解压失败{label}：{first_error}"
            ) from first_error

    @staticmethod
    def _verify(attempt_dir: Path, files: Sequence[ArchiveEntry]) -> None:
        for entry in files:
            target = attempt_dir / entry.path.replace("/", os.sep)
            if not target.exists():
                raise SevenZipFailed(
                    PK_CORRUPT,
                    f"解压结果缺少文件：{entry.path}",
                    detail=str(attempt_dir),
                )
            if target.stat().st_size != entry.size:
                raise SevenZipFailed(
                    PK_CORRUPT,
                    f"解压结果大小不符：{entry.path} "
                    f"({target.stat().st_size} != {entry.size})",
                    detail=str(attempt_dir),
                )

    @staticmethod
    def _cleanup(path: Path) -> None:
        import shutil

        shutil.rmtree(path, ignore_errors=True)
