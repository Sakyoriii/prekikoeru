from __future__ import annotations

import json
import threading
from typing import Any, Dict, Mapping, Optional

try:  # typing.Protocol 在 3.8+ 可用
    from typing import Protocol
except ImportError:  # pragma: no cover
    Protocol = object  # type: ignore[assignment]

from prekikoeru.infra.dlsite.errors import MetadataError, MetadataNotFound

API_BASE = "https://www.dlsite.com/maniax/api/=/product.json"
WORK_BASE = "https://www.dlsite.com/maniax/work/=/product_id"
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)


class TransportError(Exception):
    """网络层失败（超时/连接/DNS），由 service 决定是否重试。"""


class HttpStatusError(Exception):
    def __init__(self, status: int, url: str, reason: str = ""):
        super().__init__(f"HTTP {status} {reason}".strip() + f"：{url}")
        self.status = status
        self.url = url
        self.reason = reason


class HttpTransport(Protocol):
    def get_json(
        self,
        url: str,
        *,
        params: Optional[Mapping[str, Any]] = None,
        headers: Optional[Mapping[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> Any:
        ...

    def get_bytes(
        self,
        url: str,
        *,
        headers: Optional[Mapping[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> bytes:
        ...

    def close(self) -> None:
        ...


class HttpxTransport:
    """httpx 实现；延迟导入，缺依赖时只在真正联网时给出可读错误。"""

    def __init__(
        self,
        *,
        proxy: str = "system",
        connect_timeout: float = 10.0,
        read_timeout: float = 10.0,
    ):
        self.proxy = proxy
        self.connect_timeout = connect_timeout
        self.read_timeout = read_timeout
        self._client = None
        self._httpx = None
        self._client_lock = threading.Lock()
        self._in_flight = 0
        self._closing = False

    def _build(self):
        try:
            import httpx
        except ImportError as err:  # pragma: no cover - 运行环境缺依赖
            raise MetadataError(
                "缺少 httpx，无法访问 DLsite；请先安装依赖",
                detail=str(err),
                retryable=False,
            ) from err
        self._httpx = httpx

        kwargs: Dict[str, Any] = {
            "timeout": httpx.Timeout(self.read_timeout, connect=self.connect_timeout),
            "follow_redirects": True,
            "headers": {"User-Agent": _USER_AGENT},
        }
        proxy = (self.proxy or "system").strip()
        if proxy in ("", "none", "None", "off"):
            kwargs["trust_env"] = False
        elif proxy == "system":
            kwargs["trust_env"] = True
        else:
            kwargs["trust_env"] = False
            kwargs["proxy"] = proxy
        return httpx.Client(**kwargs)

    @property
    def client(self):
        # 两个 worker 同时首次请求时只建一个 Client，避免其中一个泄漏。
        with self._client_lock:
            if self._client is None:
                self._client = self._build()
            return self._client

    def _borrow(self):
        with self._client_lock:
            if self._client is None:
                self._client = self._build()
            self._in_flight += 1
            return self._client, self._httpx

    def _release(self, borrowed) -> None:
        to_close = None
        with self._client_lock:
            self._in_flight = max(0, self._in_flight - 1)
            if self._closing and self._in_flight == 0 and self._client is borrowed:
                to_close = self._client
                self._client = None
                self._closing = False
        if to_close is not None:
            to_close.close()

    def _handle(self, action, url: str, *, timeout: Optional[float] = None):
        client, httpx = self._borrow()
        try:
            response = action(client)
        except httpx.TimeoutException as err:
            raise TransportError(f"请求超时：{url}") from err
        except httpx.HTTPError as err:
            raise TransportError(f"网络请求失败：{url}：{err}") from err
        finally:
            self._release(client)
        if response.status_code >= 400:
            raise HttpStatusError(response.status_code, url, response.reason_phrase)
        return response

    def get_json(self, url, *, params=None, headers=None, timeout=None):
        kwargs: Dict[str, Any] = {}
        if params:
            kwargs["params"] = dict(params)
        if headers:
            kwargs["headers"] = dict(headers)
        if timeout is not None:
            kwargs["timeout"] = timeout
        response = self._handle(lambda c: c.get(url, **kwargs), url, timeout=timeout)
        try:
            return response.json()
        except ValueError as err:
            raise TransportError(f"返回内容不是 JSON：{url}") from err

    def get_bytes(self, url, *, headers=None, timeout=None):
        kwargs: Dict[str, Any] = {}
        if headers:
            kwargs["headers"] = dict(headers)
        if timeout is not None:
            kwargs["timeout"] = timeout
        response = self._handle(lambda c: c.get(url, **kwargs), url, timeout=timeout)
        return response.content

    def close(self) -> None:
        to_close = None
        with self._client_lock:
            if self._client is None:
                return
            if self._in_flight > 0:
                # 仍有在途请求时延迟到最后一笔请求结束再关，避免热改设置打断下载
                self._closing = True
                return
            to_close = self._client
            self._client = None
            self._closing = False
        if to_close is not None:
            to_close.close()


class DlsiteClient:
    """只负责 URL 与响应结构；重试/缓存/限速在 MetadataService。"""

    def __init__(self, transport: HttpTransport, *, timeout: float = 10.0):
        self.transport = transport
        self.timeout = timeout

    def product(self, workno: str, *, locale: Optional[str] = None) -> Dict[str, Any]:
        workno = (workno or "").strip().upper()
        url = API_BASE
        params: Dict[str, Any] = {"workno": workno}
        if locale:
            params["locale"] = locale
        headers = {
            "Referer": f"{WORK_BASE}/{workno}.html",
            "Accept": "application/json",
        }
        try:
            data = self.transport.get_json(url, params=params, headers=headers, timeout=self.timeout)
        except HttpStatusError as err:
            if err.status == 404:
                raise MetadataNotFound(f"作品不存在：{workno}", detail=err.url) from err
            raise MetadataError(
                f"DLsite 返回 HTTP {err.status}：{workno}",
                detail=err.url,
                retryable=err.status >= 500 or err.status == 429,
                status=err.status,
            ) from err
        except TransportError as err:
            raise MetadataError(f"访问 DLsite 失败：{workno}", detail=str(err)) from err

        if not isinstance(data, list) or not data:
            raise MetadataNotFound(f"作品不存在或已下架：{workno}")
        product = data[0]
        if not isinstance(product, dict):
            raise MetadataError(f"DLsite 返回的数据结构异常：{workno}", retryable=False)
        return product

    def download(self, url: str, *, timeout: Optional[float] = None) -> bytes:
        try:
            return self.transport.get_bytes(url, headers={"Accept": "image/*"}, timeout=timeout or self.timeout)
        except HttpStatusError as err:
            raise MetadataError(
                f"封面下载失败 HTTP {err.status}",
                detail=url,
                retryable=err.status >= 500,
                status=err.status,
            ) from err
        except TransportError as err:
            raise MetadataError("封面下载失败", detail=str(err)) from err

    def close(self) -> None:
        close = getattr(self.transport, "close", None)
        if callable(close):
            close()


def parse_json_bytes(raw: bytes) -> Any:
    """给自建 transport 用的小工具。"""
    return json.loads(raw.decode("utf-8"))
