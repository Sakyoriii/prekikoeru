from __future__ import annotations

from typing import Optional

# 错误码约定：PK-<类别><序号>
PK_NOT_FOUND = "PK-1001"
PK_UNSUPPORTED = "PK-1002"
PK_CORRUPT = "PK-1101"
PK_PASSWORD = "PK-1102"
PK_VOLUME_INCOMPLETE = "PK-1103"
PK_IO = "PK-1201"
PK_PATH_TOO_LONG = "PK-1202"
PK_DISK_FULL = "PK-1301"
PK_MEMORY = "PK-1302"
PK_TIMEOUT = "PK-1900"
PK_CANCELLED = "PK-1901"


class SevenZipError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        returncode: Optional[int] = None,
        detail: Optional[str] = None,
        retryable: bool = False,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.returncode = returncode
        self.detail = detail
        self.retryable = retryable

    def __str__(self) -> str:
        return f"[{self.code}] {self.message}"


class SevenZipFailed(SevenZipError):
    pass


class PasswordRejected(SevenZipFailed):
    """某个密码候选失败；调用方应换下一个候选，而不是判定包损坏。"""


class SevenZipTimeout(SevenZipError):
    pass


class SevenZipCancelled(SevenZipError):
    pass


class SevenZipNotFound(SevenZipError):
    pass


def classify_exit(
    returncode: int,
    stderr: str = "",
    *,
    password_attempt: bool = False,
    detail: Optional[str] = None,
) -> Optional[SevenZipFailed]:
    """把 7z 退出码映射成异常；返回 None 表示 0/1 可继续。"""
    if returncode in (0, 1):
        return None

    lowered = (stderr or "").lower()

    if "unexpected end of archive" in lowered:
        return SevenZipFailed(
            PK_VOLUME_INCOMPLETE,
            "分卷不完整或缺少后续卷",
            returncode=returncode,
            detail=detail,
            retryable=False,
        )
    if any(
        token in lowered
        for token in (
            "not enough space",
            "disk full",
            "no space left",
            "there is not enough space",
            "磁盘空间不足",
            "空间不足",
        )
    ):
        return SevenZipFailed(
            PK_DISK_FULL,
            "磁盘空间不足，7z 无法继续写入",
            returncode=returncode,
            detail=detail,
            retryable=False,
        )
    if "cannot open the file as archive" in lowered or "is not archive" in lowered:
        return SevenZipFailed(
            PK_CORRUPT,
            "文件不是可识别的压缩包",
            returncode=returncode,
            detail=detail,
        )

    if returncode == 2:
        if password_attempt or "wrong password" in lowered:
            return PasswordRejected(
                PK_PASSWORD,
                "密码错误或加密数据无法解开",
                returncode=returncode,
                detail=detail,
            )
        return SevenZipFailed(
            PK_CORRUPT,
            "归档损坏或无法解压",
            returncode=returncode,
            detail=detail,
        )
    if returncode == 7:
        return SevenZipFailed(
            PK_UNSUPPORTED,
            "7z 命令行参数错误或格式不支持",
            returncode=returncode,
            detail=detail,
        )
    if returncode == 8:
        return SevenZipFailed(
            PK_MEMORY,
            "7z 内存不足",
            returncode=returncode,
            detail=detail,
        )
    if returncode == 255:
        # header 加密且未提供密码时，7z 会等待控制台输入；stdin 关闭后以 255
        # "Break signaled" 退出。把它当成缺密码，而不是用户取消。
        if not password_attempt and "break signaled" in lowered:
            return PasswordRejected(
                PK_PASSWORD,
                "需要密码（压缩包 header 加密）",
                returncode=returncode,
                detail=detail,
            )
        return SevenZipCancelled(
            PK_CANCELLED,
            "7z 被中止",
            returncode=returncode,
            detail=detail,
        )
    return SevenZipFailed(
        PK_CORRUPT,
        f"7z 返回未知错误码 {returncode}",
        returncode=returncode,
        detail=detail,
    )
