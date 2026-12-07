from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from typing import Optional, Tuple

from prekikoeru.app.pipeline import Pipeline
from prekikoeru.app.scheduling import ExtractionGate, GlobalExtractionLimiter
from prekikoeru.app.stages.rename import RenameStage, build_icon_writer
from prekikoeru.app.task_manager import EventCallback, TaskManager
from prekikoeru.core.appdirs import AppPaths, app_paths
from prekikoeru.core.config import (
    AppConfig,
    ConfigError,
    LoadedConfig,
    load_config,
    resolve_paths,
    validate_config,
)
from prekikoeru.core.passwords import (
    PasswordContext,
    PasswordLibrary,
    TemporaryPasswordStore,
)
from prekikoeru.infra.dlsite.cache import MetadataCache
from prekikoeru.infra.dlsite.client import DlsiteClient, HttpxTransport
from prekikoeru.infra.dlsite.service import MetadataService
from prekikoeru.infra.sevenzip.adapter import SevenZip
from prekikoeru.infra.sevenzip.errors import PK_NOT_FOUND, SevenZipNotFound
from prekikoeru.infra.sevenzip.locator import find_7z
from prekikoeru.infra.sqlite.state import TaskStore


def prepare_paths(
    root: Optional[Path],
    portable: bool,
) -> Tuple[AppPaths, Optional[Tuple[Path, Path, str]]]:
    """确定数据目录；默认目录不可写时退回 exe/data 或 %TEMP%。

    返回 (paths, fallback)，fallback 为 (原目录, 实际目录, 原因)。
    """
    if root is not None:
        return app_paths(root, portable=portable).ensure(), None
    preferred = app_paths(None, portable=portable)
    try:
        return preferred.ensure(), None
    except OSError as err:
        candidates = []
        if not getattr(sys, "frozen", False):
            candidates.append(Path(tempfile.gettempdir()) / "prekikoeru")
        cwd_data = Path.cwd() / "data"
        if cwd_data != preferred.root:
            candidates.append(cwd_data)
        for candidate in candidates:
            try:
                return app_paths(candidate).ensure(), (preferred.root, candidate, str(err))
            except OSError:
                continue
        raise


class Runtime:
    """应用运行时的组装根：配置、状态库、密码库、7z、元数据、流水线。

    CLI 和本机引擎都只从这里拿依赖；不在界面层 new 适配器。
    """

    def __init__(
        self,
        *,
        config: AppConfig,
        loaded: LoadedConfig,
        paths: AppPaths,
        store: TaskStore,
        library: PasswordLibrary,
        temp_passwords: TemporaryPasswordStore,
        metadata: MetadataService,
        rename_stage: RenameStage,
        sevenzip: Optional[SevenZip] = None,
        data_root_fallback: Optional[Tuple[Path, Path, str]] = None,
        config_path: Optional[Path] = None,
    ):
        self.config = config
        self.loaded = loaded
        # 保存设置时用真实路径；调用方传了自定义配置就跟着走
        self.config_path = Path(config_path) if config_path is not None else paths.config
        self.data_root_fallback = data_root_fallback
        self.paths = paths
        self.store = store
        self.library = library
        self.temp_passwords = temp_passwords
        self.metadata = metadata
        self.rename_stage = rename_stage
        self.sevenzip = sevenzip
        self.interrupted = []
        self.pipeline: Optional[Pipeline] = None
        self.manager: Optional[TaskManager] = None
        # V2.1：固定全局 7z 许可 + MT/ST/IO 解压门；每个 Runtime 一个实例
        self.limiter: Optional[GlobalExtractionLimiter] = None
        self.gate: Optional[ExtractionGate] = None

    # ---- 构建 ----------------------------------------------------------
    @classmethod
    def create(
        cls,
        *,
        root: Optional[Path] = None,
        config_path: Optional[Path] = None,
        portable: bool = False,
        need_sevenzip: bool = True,
        sevenzip: Optional[SevenZip] = None,
        on_event: EventCallback = None,
        # None = 取 config.extraction.task_workers（默认 2）；显式传值优先
        max_workers: Optional[int] = None,
        global_7z_limit: Optional[int] = None,
        skip_processed: bool = True,
        detect_interrupted: bool = True,
    ) -> "Runtime":
        paths, data_root_fallback = prepare_paths(root, portable)
        config_file = Path(config_path) if config_path is not None else paths.config
        loaded = load_config(config_file)
        if global_7z_limit is not None:
            # CLI 覆盖只作用于本次运行，不写回配置文件
            loaded.config.extraction.global_7z_limit = int(global_7z_limit)
        errors = validate_config(loaded.config)
        if errors:
            raise ConfigError("配置无效：" + "；".join(errors))
        config = loaded.config
        resolve_paths(config)
        worker_count = (
            config.extraction.task_workers if max_workers is None else max_workers
        )

        store = TaskStore(paths.state)
        interrupted = store.mark_interrupted() if detect_interrupted else []
        library = PasswordLibrary.load(paths.passwords)
        temp_passwords = TemporaryPasswordStore(store.load_temp_passwords())
        password_context = PasswordContext(temp=temp_passwords, library=library)

        cache = MetadataCache(paths.cache)
        transport = HttpxTransport(
            proxy=config.metadata.proxy,
            connect_timeout=config.metadata.connect_timeout,
            read_timeout=config.metadata.read_timeout,
        )
        metadata = MetadataService(DlsiteClient(transport), config.metadata, cache=cache)
        rename_stage = RenameStage(
            metadata,
            config.renaming,
            icon_writer=build_icon_writer(metadata, remove_jpg=config.renaming.remove_jpg),
        )

        if sevenzip is None and need_sevenzip:
            install = find_7z(config.extraction.sevenzip_path)
            if install is None:
                raise SevenZipNotFound(
                    PK_NOT_FOUND,
                    "未找到 7z.exe；请在配置 extraction.sevenzip_path 指定，或安装 7-Zip",
                )
            sevenzip = SevenZip.from_install(
                install, encoding=config.extraction.encoding
            )

        runtime = cls(
            config=config,
            loaded=loaded,
            paths=paths,
            store=store,
            library=library,
            temp_passwords=temp_passwords,
            metadata=metadata,
            rename_stage=rename_stage,
            sevenzip=sevenzip,
            data_root_fallback=data_root_fallback,
            config_path=config_file,
        )
        runtime.interrupted = interrupted
        limiter = GlobalExtractionLimiter(config.extraction.global_7z_limit)
        gate = ExtractionGate(
            st_limit=worker_count,
            io_limit=worker_count,
        )
        runtime.limiter = limiter
        runtime.gate = gate
        if sevenzip is not None:
            runtime.pipeline = Pipeline(
                sevenzip,
                config,
                password_context=password_context,
                rename_stage=rename_stage,
                limiter=limiter,
                gate=gate,
                task_workers=worker_count,
            )
            manager = TaskManager(
                store,
                runtime.pipeline.run,
                max_workers=worker_count,
                on_event=on_event,
                skip_processed=skip_processed,
                temp_passwords=temp_passwords,
                rename=runtime.pipeline.retry_rename,
            )
            runtime.pipeline.on_child = lambda parent, child: manager.submit(
                child,
                parent_id=parent.id,
                merge_into=parent.output_root,
            )
            runtime.pipeline.on_update = lambda task: manager.emit("progress", task)
            runtime.pipeline.on_milestone = lambda task: manager.emit(
                "progress", task, force=True
            )
            runtime.manager = manager
        return runtime

    # ---- 便捷访问 ------------------------------------------------------
    @property
    def output_dir(self) -> Path:
        path = Path(self.config.paths.output)
        return path if path.is_absolute() else Path.cwd() / path

    def add_passwords(self, values) -> int:
        added = self.temp_passwords.add_many(values)
        if added:
            self.store.save_temp_passwords(self.temp_passwords.items)
        return added

    def close(self) -> None:
        if self.manager is not None:
            self.manager.shutdown()
            self.manager = None
        if self.gate is not None:
            self.gate.close()
        if self.limiter is not None:
            self.limiter.close()
        try:
            self.library.save(self.paths.passwords)
        except OSError:
            pass
        close = getattr(self.metadata.client, "close", None)
        if callable(close):
            close()
