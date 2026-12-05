from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Mapping, Optional

from prekikoeru.core.config import RenamingConfig
from prekikoeru.core.postprocess import TemplateError, rename_folder
from prekikoeru.core.rename import build_new_name
from prekikoeru.core.scan import WorkFolder, find_work_folders
from prekikoeru.infra.dlsite.errors import MetadataError, RenameError

IconWriter = Callable[[Path, str, str], None]


@dataclass
class RenameResult:
    rjcode: str
    folder: Path
    new_folder: Optional[Path] = None
    status: str = "renamed"  # renamed | unchanged | failed
    code: Optional[str] = None
    message: str = ""
    warnings: List[str] = field(default_factory=list)

    @property
    def failed(self) -> bool:
        return self.status == "failed"


@dataclass
class RenameOutcome:
    root: Path
    results: List[RenameResult] = field(default_factory=list)
    new_root: Optional[Path] = None
    cancelled: bool = False

    @property
    def renamed(self) -> List[RenameResult]:
        return [item for item in self.results if item.status == "renamed"]

    @property
    def failed(self) -> List[RenameResult]:
        return [item for item in self.results if item.failed]

    @property
    def warnings(self) -> List[str]:
        collected: List[str] = []
        for item in self.results:
            collected.extend(item.warnings)
        return collected

    def first_failure(self) -> Optional[RenameResult]:
        for item in self.results:
            if item.failed:
                return item
        return None


class RenameStage:
    """按 DLsite 元数据重命名解压结果里的作品目录。

    失败只降级为“保留原名 + 需要关注”，绝不回滚解压结果；图标失败只记 warning。
    """

    def __init__(
        self,
        metadata_service,
        config: RenamingConfig,
        *,
        icon_writer: Optional[IconWriter] = None,
    ):
        self.metadata = metadata_service
        self.config = config
        self.icon_writer = icon_writer

    def run(
        self,
        root: Path,
        *,
        cancel: Optional[threading.Event] = None,
        overrides: Optional[Mapping[Path, str]] = None,
    ) -> RenameOutcome:
        root = Path(root)
        override_map = dict(overrides or {})
        outcome = RenameOutcome(root=root)
        for work in find_work_folders(root, max_depth=self.config.scan_depth):
            if cancel is not None and cancel.is_set():
                outcome.cancelled = True
                break
            outcome.results.append(
                self._rename_one(work, outcome, rjcode=override_map.get(work.path))
            )
        return outcome

    def rename_as(self, folder: Path, rjcode: str) -> RenameResult:
        """按指定 RJ 重命名某个目录；目录名里没有 RJ 也能用（补号/套娃场景）。"""
        folder = Path(folder)
        outcome = RenameOutcome(root=folder)
        return self._rename_one(
            WorkFolder(rjcode=rjcode, path=folder), outcome, rjcode=rjcode
        )

    # ---- internals -----------------------------------------------------
    def _rename_one(
        self, work: WorkFolder, outcome: RenameOutcome, *, rjcode: Optional[str] = None
    ) -> RenameResult:
        code = rjcode or work.rjcode
        result = RenameResult(rjcode=code, folder=work.path)
        try:
            metadata = self.metadata.resolve(
                code,
                title_order=tuple(self.config.title_language_order or ()),
                rjcode_order=tuple(self.config.rjcode_language_order or ()),
            )
        except MetadataError as err:
            return self._fail(result, err.code, err.message)

        try:
            new_name = build_new_name(metadata.to_template_values(), self.config)
        except TemplateError as err:
            return self._fail(result, RenameError.code, f"重命名模板错误：{err}")

        if (
            self.icon_writer is not None
            and self.config.make_icon
            and metadata.cover_url
        ):
            try:
                self.icon_writer(work.path, code, metadata.cover_url)
            except Exception as err:  # 图标不是关键路径
                result.warnings.append(f"[{code}] 设置封面失败：{err}")

        is_root = _same_path(work.path, outcome.root)
        try:
            new_path = rename_folder(work.path, new_name)
        except (OSError, RenameError) as err:
            code = getattr(err, "code", RenameError.code)
            return self._fail(result, code, f"重命名失败：{err}")

        result.new_folder = new_path
        result.status = "renamed" if new_path != work.path else "unchanged"
        if is_root:
            outcome.new_root = new_path
        return result

    @staticmethod
    def _fail(result: RenameResult, code: str, message: str) -> RenameResult:
        result.status = "failed"
        result.code = code
        result.message = message
        return result


def _same_path(left: Path, right: Path) -> bool:
    try:
        return left.resolve() == right.resolve()
    except OSError:
        return left.absolute() == right.absolute()


def build_icon_writer(service, *, remove_jpg: bool = True) -> IconWriter:
    """把 MetadataService 的下载能力和图标写入拼成 RenameStage 需要的回调。"""
    from prekikoeru.infra.dlsite.icon import write_folder_icon

    def writer(folder: Path, rjcode: str, cover_url: str) -> None:
        write_folder_icon(
            folder,
            rjcode,
            cover_url,
            fetch=service.download,
            remove_jpg=remove_jpg,
        )

    return writer
