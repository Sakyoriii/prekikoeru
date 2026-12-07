from __future__ import annotations

import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Sequence, Tuple

from prekikoeru.core.encoding import recover_mojibake_name
from prekikoeru.core.models import ArchiveInfo
from prekikoeru.core.volumes import (
    VolumeSet,
    analyze_volume_set,
    detect_renamed_volume_set,
)
from prekikoeru.infra.sevenzip.errors import (
    PK_CORRUPT,
    PK_NOT_FOUND,
    PK_VOLUME_INCOMPLETE,
    PasswordRejected,
    SevenZipCancelled,
    SevenZipError,
    SevenZipFailed,
    SevenZipNotFound,
    SevenZipTimeout,
    classify_exit,
)
from prekikoeru.infra.sevenzip.listing import SltParseError, parse_slt
from prekikoeru.infra.sevenzip.locator import SevenZipInstall
from prekikoeru.infra.sevenzip.progress import ExtractProgress, ProgressParser
from prekikoeru.infra.sevenzip.runner import Runner, SubprocessRunner

ProgressCallback = Optional[Callable[[ExtractProgress], None]]
_OBF_MAIN = re.compile(r"^(?P<base>.+?)\.7[^\d]z$")
_OBF_PART = re.compile(r"^(?P<base>.+?)\.7(?P<num>\d{2,3})$")
_ZIP_HEADERS = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
_7Z_HEADER = b"7z\xbc\xaf\x27\x1c"


@dataclass
class ExtractResult:
    returncode: int
    dest: Path
    stdout: str = ""
    stderr: str = ""


@dataclass
class PreparedArchive:
    """探测后的归档：path 是要传给 7z 的入口，info.path 是用户原始路径。"""

    path: Path
    info: ArchiveInfo
    volume_set: Optional[VolumeSet] = None
    temp_dir: Optional[Path] = None
    # 视频隐写包：7z 需要 -t#（按文件头猜类型），否则 mp4/mkv 会被当普通文件
    force_type: bool = False

    def close(self) -> None:
        if self.temp_dir is not None:
            shutil.rmtree(self.temp_dir, ignore_errors=True)
            self.temp_dir = None

    def __enter__(self) -> "PreparedArchive":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()



class SevenZip:
    """7-Zip CLI 的薄适配器。

    约定：
    - 上层只拿到 ArchiveInfo/ExtractProgress/异常，不接触命令行字符串。
    - 输出统一按 UTF-8 读；命令行参数一律用 list 传给 Popen。
    - 测试时注入 fake Runner，不启动真实 7z。
    """

    def __init__(
        self,
        exe: Path,
        *,
        runner: Optional[Runner] = None,
        version: Optional[str] = None,
        encoding: str = "auto",
    ):
        self.exe = Path(exe)
        self.runner = runner or SubprocessRunner()
        self.version = version
        self.encoding = encoding

    @classmethod
    def from_install(
        cls,
        install: SevenZipInstall,
        *,
        runner: Optional[Runner] = None,
        encoding: str = "auto",
    ) -> "SevenZip":
        return cls(install.path, runner=runner, version=install.version, encoding=encoding)

    def _base(self, command: str) -> list:
        return [str(self.exe), command, "-sccUTF-8"]

    _CODEPAGE_ARGS = {
        "shift_jis": 932,
        "utf-8": 65001,
    }

    @staticmethod
    def _is_zip(archive: Path) -> bool:
        return Path(archive).suffix.lower() == ".zip"

    @staticmethod
    def _name_score(info: ArchiveInfo) -> int:
        """粗略判断文件名是否像 Shift-JIS 被按系统代码页解码后的乱码。"""
        bad = set("‚ƒ„…†‡ˆ‰Š‹ŒŽ™š›œžŸ¢£¤¥¦§¨©ª«¬®¯°±²³´µ¶·¸¹º»¼½¾¿")
        score = 0
        for entry in info.entries:
            # Shift-JIS 被按 GBK 解码：e.g. おまけ -> 偍傑偗。
            # 这类名字的“字面”看起来像正常 CJK，仅靠乱码标点抓不到；
            # 能反向还原且还原结果含假名时，强烈降低当前列目录的可信度。
            if any(
                recover_mojibake_name(part) is not None
                for part in entry.path.split("/")
            ):
                score -= 12
            for char in entry.path:
                if char == "\ufffd":
                    score -= 20
                elif char in bad:
                    score -= 2
                elif "\u3040" <= char <= "\u30ff":
                    score += 2
                elif char in "縺繧譁螟荳":
                    score -= 4
        return score

    @staticmethod
    def _listing_error_text(stdout: str, stderr: str) -> str:
        """提取 `7z l -slt` 输出里的错误诊断文本。

        7z 在列目录遇到缺卷/截断时常把 `ERRORS:\\nUnexpected end of archive` 写到
        stdout 而不是 stderr；只看 stderr 会把缺卷误判成密码错误。
        """
        parts = []
        if stderr and stderr.strip():
            parts.append(stderr.strip())
        if stdout:
            lines = stdout.replace("\r\n", "\n").replace("\r", "\n").split("\n")
            in_errors = False
            for line in lines:
                stripped = line.strip()
                if stripped == "ERRORS:":
                    in_errors = True
                    continue
                if in_errors:
                    if not stripped or stripped.startswith("-") or " = " in line:
                        in_errors = False
                        continue
                    parts.append(stripped)
        return "\n".join(parts)

    def _list_once(
        self,
        archive: Path,
        password: Optional[str],
        codepage: Optional[int],
        *,
        timeout: Optional[float],
        cancel,
        force_type: bool = False,
    ) -> ArchiveInfo:
        args = self._base("l") + ["-slt"]
        if force_type:
            args.append("-t#")
        if codepage is not None and self._is_zip(archive):
            args.append(f"-mcp={codepage}")
        args += self._password_arg(password)
        args.append(str(archive))
        try:
            result = self.runner.run(args, timeout=timeout, cancel=cancel)
        except OSError as err:
            raise SevenZipNotFound(PK_NOT_FOUND, f"无法启动 7z：{err}") from err

        if result.cancelled:
            raise SevenZipCancelled("PK-1901", "列目录已取消")
        if result.timed_out:
            raise SevenZipTimeout("PK-1900", "列目录超时")
        diag = self._listing_error_text(result.stdout, result.stderr)
        error = classify_exit(
            result.returncode,
            diag,
            password_attempt=bool(password),
            detail=(result.stderr or diag)[-2000:],
        )
        if error is not None:
            raise error

        try:
            info = parse_slt(result.stdout, archive_path=archive)
        except SltParseError as err:
            raise SevenZipFailed(
                PK_CORRUPT,
                "无法解析 7z 列目录输出",
                returncode=result.returncode,
                detail=str(err),
            ) from err
        info.path = archive
        info.codepage = codepage
        return info

    def _password_arg(self, password: Optional[str]) -> list:
        # 空密码不传 -p：7z 的 -p 单独出现会提示输入
        return [f"-p{password}"] if password else []

    def _scan_volume_set(self, archive: Path) -> Optional[VolumeSet]:
        try:
            siblings = [p for p in archive.parent.iterdir() if p.is_file()]
        except OSError:
            return None
        return analyze_volume_set(siblings, archive)

    @staticmethod
    def _missing_text(volume: VolumeSet) -> str:
        """缺卷编号压成区间；避免几千个卷号把错误消息撑到 10KB。"""
        numbers = list(volume.missing)
        if not numbers:
            return "最终 .zip"
        ranges = []
        for number in numbers:
            if ranges and number == ranges[-1][1] + 1:
                ranges[-1][1] = number
            else:
                ranges.append([number, number])
        parts = [
            str(start) if start == end else f"{start}-{end}"
            for start, end in ranges
        ]
        if len(parts) > 8:
            return ", ".join(parts[:8]) + f" …（共 {len(numbers)} 卷）"
        return ", ".join(parts)

    @staticmethod
    def _make_volume_temp_dir(parent: Path, prefix: str) -> Path:
        """优先在源目录同卷建临时目录以支持硬链接零拷贝；不可写时退回系统临时目录。"""
        try:
            return Path(tempfile.mkdtemp(prefix=f".pkvol-{prefix}-", dir=str(parent)))
        except OSError:
            return Path(tempfile.mkdtemp(prefix=f"prekikoeru-{prefix}-"))

    def _materialize_rar(self, volume: VolumeSet):
        """把 RAR 分卷硬链接/复制到临时目录，改成 7z 规范名；原文件不动。"""
        temp_dir = self._make_volume_temp_dir(volume.entry_point.parent, "rar")
        base = Path(volume.family).name or "archive"
        for index, source in enumerate(volume.paths, 1):
            target = temp_dir / f"{base}.part{index:02d}.rar"
            try:
                os.link(source, target)
            except OSError:
                shutil.copy2(source, target)
        entry = temp_dir / f"{base}.part01.rar"
        return entry, temp_dir

    def _materialize_obfuscated(self, archive: Path) -> Optional[Tuple[Path, Path]]:
        """处理 1919.7删z + 1919.701/702 这类改名分卷；只在临时目录建规范名。"""
        name = archive.name
        match = _OBF_MAIN.match(name) or _OBF_PART.match(name)
        if not match:
            return None
        base = match.group("base")
        try:
            siblings = [path for path in archive.parent.iterdir() if path.is_file()]
        except OSError:
            return None
        main = next((path for path in siblings if _OBF_MAIN.match(path.name) and _OBF_MAIN.match(path.name).group("base") == base), None)
        parts = sorted(
            (
                path
                for path in siblings
                if _OBF_PART.match(path.name) and _OBF_PART.match(path.name).group("base") == base
            ),
            key=lambda path: path.name.lower(),
        )
        if main is None or not parts:
            return None
        try:
            with open(parts[0], "rb") as file:
                head = file.read(8)
        except OSError:
            return None

        temp_dir = self._make_volume_temp_dir(archive.parent, "obf")
        try:
            if head.startswith(_ZIP_HEADERS):
                for index, source in enumerate(parts, 1):
                    target = temp_dir / f"{base}.z{index:02d}"
                    self._link_or_copy(source, target)
                entry = temp_dir / f"{base}.zip"
                self._link_or_copy(main, entry)
                return entry, temp_dir
            if head.startswith(_7Z_HEADER):
                try:
                    main_head = main.read_bytes()[:8]
                except OSError:
                    main_head = b""
                index = 1
                if main_head.startswith(_7Z_HEADER):
                    self._link_or_copy(main, temp_dir / f"{base}.7z.001")
                    index = 2
                for source in parts:
                    self._link_or_copy(source, temp_dir / f"{base}.7z.{index:03d}")
                    index += 1
                if not main_head.startswith(_7Z_HEADER):
                    self._link_or_copy(main, temp_dir / f"{base}.7z.{index:03d}")
                return temp_dir / f"{base}.7z.001", temp_dir
        except OSError:
            shutil.rmtree(temp_dir, ignore_errors=True)
            return None
        shutil.rmtree(temp_dir, ignore_errors=True)
        return None

    @staticmethod
    def _link_or_copy(source: Path, target: Path) -> None:
        try:
            os.link(source, target)
        except OSError:
            shutil.copy2(source, target)

    def _materialize_renamed_volumes(self, archive: Path):
        """把改名分卷（.114514/.1919/.810 + .bat）硬链接成规范 .7z.001…

        临时目录建在**同卷**的源目录里，避免 5GB 级分卷退化成跨盘复制；
        原文件不动，PreparedArchive.close() 负责清理。
        """
        try:
            siblings = [path for path in archive.parent.iterdir() if path.is_file()]
        except OSError:
            return None
        plan = detect_renamed_volume_set(siblings, archive)
        if plan is None:
            return None
        try:
            temp_dir = Path(tempfile.mkdtemp(prefix=".pkvol-", dir=str(archive.parent)))
        except OSError:
            return None
        try:
            for source, name in zip(plan.members, plan.canonical):
                self._link_or_copy(source, temp_dir / name)
        except OSError:
            shutil.rmtree(temp_dir, ignore_errors=True)
            return None
        return temp_dir / plan.canonical[0], temp_dir

    def prepare(
        self,
        archive: Path,
        password: Optional[str] = None,
        *,
        timeout: Optional[float] = 60.0,
        cancel=None,
        force_type: bool = False,
    ) -> PreparedArchive:
        """识别分卷、校验完整性、选择入口；RAR/改名分卷走临时兜底。"""
        obfuscated = self._materialize_obfuscated(archive)
        if obfuscated is not None:
            entry, temp_dir = obfuscated
            try:
                info = self.list(
                    entry, password, timeout=timeout, cancel=cancel, force_type=force_type
                )
            except Exception:
                shutil.rmtree(temp_dir, ignore_errors=True)
                raise
            info.path = archive
            return PreparedArchive(
                path=entry, info=info, temp_dir=temp_dir, force_type=force_type
            )

        # 改名分卷：0721.114514/.1919/.810 + ren .bat → 规范 .7z.001…
        renamed = self._materialize_renamed_volumes(archive)
        if renamed is not None:
            entry, temp_dir = renamed
            try:
                info = self.list(
                    entry, password, timeout=timeout, cancel=cancel, force_type=force_type
                )
            except Exception:
                shutil.rmtree(temp_dir, ignore_errors=True)
                raise
            info.path = archive
            return PreparedArchive(
                path=entry, info=info, temp_dir=temp_dir, force_type=force_type
            )

        volume = self._scan_volume_set(archive)
        entry = volume.entry_point if volume is not None else archive

        # 文件名不是分卷的可靠证据：为防在线解压/伪装而随手改的后缀（RJ01749222.77、
        # x.2024…）同样会被当成数字卷，再按「缺 1~76 卷」直接拒解。缺号只出现在
        # 开头时先让 7z 实际打开一次：能打开就按单包处理，打不开才判分卷不完整。
        ambiguous_numeric = (
            volume is not None and volume.kind == "numeric" and volume.missing_is_prefix
        )
        if volume is not None and not ambiguous_numeric:
            if not volume.complete or (volume.kind == "zip_legacy" and volume.note):
                raise SevenZipFailed(
                    PK_VOLUME_INCOMPLETE,
                    f"分卷不完整，缺少：{self._missing_text(volume)}",
                    detail=str(volume.paths),
                )

        try:
            info = self.list(
                entry, password, timeout=timeout, cancel=cancel, force_type=force_type
            )
        except PasswordRejected:
            raise
        except SevenZipFailed as first_error:
            if ambiguous_numeric:
                raise SevenZipFailed(
                    PK_VOLUME_INCOMPLETE,
                    f"分卷不完整，缺少：{self._missing_text(volume)}",
                    detail=str(volume.paths),
                ) from first_error
            if volume is None or volume.kind != "rar":
                raise
            try:
                temp_entry, temp_dir = self._materialize_rar(volume)
            except OSError:
                raise first_error
            try:
                info = self.list(
                    temp_entry,
                    password,
                    timeout=timeout,
                    cancel=cancel,
                    force_type=force_type,
                )
            except Exception:
                shutil.rmtree(temp_dir, ignore_errors=True)
                raise
            info.path = archive
            return PreparedArchive(
                path=temp_entry,
                info=info,
                volume_set=volume,
                temp_dir=temp_dir,
                force_type=force_type,
            )

        if ambiguous_numeric:
            # 7z 能打开：文件名只是伪装，按单包处理，别再把邻居当分卷去清理/合并。
            volume = None

        info.path = archive
        if volume is not None and info.volume_count is not None:
            if info.volume_count != volume.count:
                raise SevenZipFailed(
                    PK_VOLUME_INCOMPLETE,
                    f"7z 报告 {info.volume_count} 卷，实际找到 {volume.count} 个",
                    detail=str(volume.paths),
                )
        return PreparedArchive(
            path=entry, info=info, volume_set=volume, force_type=force_type
        )

    def prepare_with_passwords(
        self,
        archive: Path,
        passwords: Sequence[Optional[str]],
        *,
        timeout: Optional[float] = 60.0,
        cancel=None,
        force_type: bool = False,
        on_attempt: Optional[Callable[[int, int, Optional[str]], None]] = None,
    ) -> Tuple[PreparedArchive, Optional[str]]:
        """只物化一次分卷并在同一入口上依次试密码，避免加密头分卷每试错一次就重复建临时目录/复制。"""
        attempts = list(passwords) if passwords else [None]
        temp_dir: Optional[Path] = None
        volume: Optional[VolumeSet] = None
        ambiguous_numeric = False

        obfuscated = self._materialize_obfuscated(archive)
        if obfuscated is not None:
            entry, temp_dir = obfuscated
        else:
            renamed = self._materialize_renamed_volumes(archive)
            if renamed is not None:
                entry, temp_dir = renamed
            else:
                volume = self._scan_volume_set(archive)
                entry = volume.entry_point if volume is not None else archive
                ambiguous_numeric = (
                    volume is not None
                    and volume.kind == "numeric"
                    and volume.missing_is_prefix
                )
                if volume is not None and not ambiguous_numeric:
                    if not volume.complete or (volume.kind == "zip_legacy" and volume.note):
                        raise SevenZipFailed(
                            PK_VOLUME_INCOMPLETE,
                            f"分卷不完整，缺少：{self._missing_text(volume)}",
                            detail=str(volume.paths),
                        )

        last_error: Optional[SevenZipError] = None
        rar_materialized = False
        total = len(attempts)
        try:
            for idx, password in enumerate(attempts, 1):
                if cancel is not None and cancel.is_set():
                    raise SevenZipCancelled("PK-1901", "探测已取消")
                if on_attempt is not None:
                    on_attempt(idx, total, password)
                try:
                    info = self.list(
                        entry,
                        password,
                        timeout=timeout,
                        cancel=cancel,
                        force_type=force_type,
                    )
                except PasswordRejected as err:
                    last_error = err
                    continue
                except SevenZipCancelled:
                    raise
                except SevenZipFailed as first_error:
                    if ambiguous_numeric and temp_dir is None:
                        raise SevenZipFailed(
                            PK_VOLUME_INCOMPLETE,
                            f"分卷不完整，缺少：{self._missing_text(volume)}",
                            detail=str(volume.paths),
                        ) from first_error
                    if (
                        not rar_materialized
                        and temp_dir is None
                        and volume is not None
                        and volume.kind == "rar"
                    ):
                        try:
                            temp_entry, temp_dir = self._materialize_rar(volume)
                        except OSError:
                            last_error = first_error
                            continue
                        entry = temp_entry
                        rar_materialized = True
                        try:
                            info = self.list(
                                entry,
                                password,
                                timeout=timeout,
                                cancel=cancel,
                                force_type=force_type,
                            )
                        except PasswordRejected as err:
                            last_error = err
                            continue
                        except SevenZipCancelled:
                            raise
                        except SevenZipFailed as err:
                            last_error = err
                            continue
                    else:
                        last_error = first_error
                        continue

                if ambiguous_numeric:
                    volume = None
                info.path = archive
                if (
                    temp_dir is None
                    and volume is not None
                    and info.volume_count is not None
                    and info.volume_count != volume.count
                ):
                    raise SevenZipFailed(
                        PK_VOLUME_INCOMPLETE,
                        f"7z 报告 {info.volume_count} 卷，实际找到 {volume.count} 个",
                        detail=str(volume.paths),
                    )
                return (
                    PreparedArchive(
                        path=entry,
                        info=info,
                        volume_set=volume,
                        temp_dir=temp_dir,
                        force_type=force_type,
                    ),
                    password,
                )
        except Exception:
            if temp_dir is not None:
                shutil.rmtree(temp_dir, ignore_errors=True)
            raise

        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
        if last_error is not None:
            raise last_error
        raise PasswordRejected("PK-1102", "需要密码")

    def list(
        self,
        archive: Path,
        password: Optional[str] = None,
        *,
        timeout: Optional[float] = 60.0,
        cancel=None,
        force_type: bool = False,
    ) -> ArchiveInfo:
        codepage = self._CODEPAGE_ARGS.get(self.encoding) if self._is_zip(Path(archive)) else None
        if codepage is not None:
            return self._list_once(
                archive, password, codepage, timeout=timeout, cancel=cancel,
                force_type=force_type,
            )

        info = self._list_once(
            archive, password, None, timeout=timeout, cancel=cancel,
            force_type=force_type,
        )
        if (
            self.encoding != "auto"
            or not self._is_zip(Path(archive))
            or self._name_score(info) >= 0
        ):
            return info

        # auto：默认代码页看起来像乱码，改用 Shift-JIS 再列一次，按分数取更干净的。
        try:
            shifted = self._list_once(
                archive, password, 932, timeout=timeout, cancel=cancel,
                force_type=force_type,
            )
        except SevenZipError:
            return info
        if self._name_score(shifted) > self._name_score(info):
            return shifted
        return info

    def extract(
        self,
        archive: Path,
        dest: Path,
        *,
        password: Optional[str] = None,
        entries: Optional[Sequence[str]] = None,
        on_progress: ProgressCallback = None,
        cancel=None,
        timeout: Optional[float] = None,
        idle_timeout: Optional[float] = 600.0,
        password_attempt: Optional[bool] = None,
        codepage: Optional[int] = None,
        on_spawn: Optional[Callable[[int], None]] = None,
        on_exit: Optional[Callable[[int], None]] = None,
        force_type: bool = False,
        mmt: Optional[int] = None,
    ) -> ExtractResult:
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)

        args = self._base("x") + ["-y", "-bsp1", "-bso1", "-bse2"]
        if mmt is not None:
            args.append(f"-mmt={int(mmt)}")
        if force_type:
            args.append("-t#")
        if codepage is not None and self._is_zip(archive):
            args.append(f"-mcp={codepage}")
        args += self._password_arg(password)
        args += [f"-o{dest}", str(archive)]
        if entries:
            # -spd: 关闭通配符匹配，条目名里的 * ? [ ] 按字面处理
            args.append("-spd")
            args += [str(entry) for entry in entries]

        parser = ProgressParser()

        def handle_line(line: str) -> None:
            progress = parser.feed(line)
            if progress is not None and on_progress is not None:
                on_progress(progress)

        try:
            result = self.runner.run(
                args,
                on_stdout_line=handle_line,
                timeout=timeout,
                idle_timeout=idle_timeout,
                cancel=cancel,
                on_spawn=on_spawn,
                on_exit=on_exit,
            )
        except OSError as err:
            raise SevenZipNotFound(PK_NOT_FOUND, f"无法启动 7z：{err}") from err

        if result.cancelled:
            raise SevenZipCancelled("PK-1901", "解压已取消")
        if result.timed_out:
            raise SevenZipTimeout("PK-1900", "解压超时（或无输出超时）")

        if password_attempt is None:
            password_attempt = bool(password)
        error = classify_exit(
            result.returncode,
            result.stderr,
            password_attempt=password_attempt,
            detail=result.stderr[-2000:],
        )
        if error is not None:
            raise error

        return ExtractResult(
            returncode=result.returncode,
            dest=dest,
            stdout=result.stdout,
            stderr=result.stderr,
        )
