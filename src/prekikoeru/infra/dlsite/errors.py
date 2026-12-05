from __future__ import annotations

from typing import Optional

PK_METADATA = "PK-2001"
PK_RENAME_CONFLICT = "PK-2002"
# RJ 在 DLsite 上查不到（不存在/已下架）：不是任务失败，只是还差一次改名
PK_NO_MATCH = "PK-2003"


class MetadataError(Exception):
    """DLsite 元数据获取失败；默认可重试，404/数据异常不可重试。"""

    code = PK_METADATA

    def __init__(
        self,
        message: str,
        *,
        detail: Optional[str] = None,
        retryable: bool = True,
        status: Optional[int] = None,
    ):
        super().__init__(message)
        self.message = message
        self.detail = detail
        self.retryable = retryable
        self.status = status


class MetadataNotFound(MetadataError):
    code = PK_NO_MATCH

    def __init__(self, message: str = "作品不存在或已下架", *, detail: Optional[str] = None):
        super().__init__(message, detail=detail, retryable=False, status=404)


class RenameError(Exception):
    """重命名失败；不阻断解压，只把任务标为需要关注。"""

    code = PK_RENAME_CONFLICT

    def __init__(self, message: str, *, code: Optional[str] = None, detail: Optional[str] = None):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        self.detail = detail
