from __future__ import annotations

import threading
import time
from dataclasses import replace
from typing import Any, Callable, Dict, List, Optional, Sequence

from prekikoeru.core.config import MetadataConfig
from prekikoeru.infra.dlsite.cache import MetadataCache
from prekikoeru.infra.dlsite.client import DlsiteClient
from prekikoeru.infra.dlsite.errors import MetadataError
from prekikoeru.infra.dlsite.models import (
    WorkMetadata,
    normalize_workno,
    parse_language_editions,
    parse_product,
)


class MetadataService:
    """元数据门面：缓存 → 限速 → 重试/退避 → 语言版本选择。

    retry 表示“首次之外的重试次数”（总请求数 = retry + 1）。
    """

    def __init__(
        self,
        client: DlsiteClient,
        config: MetadataConfig,
        *,
        cache: Optional[MetadataCache] = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        self.client = client
        self.config = config
        self.cache = cache
        self._sleep = sleep
        self._monotonic = monotonic
        self._throttle_lock = threading.Lock()
        self._last_request: Optional[float] = None

    # ---- 网络 ----------------------------------------------------------
    def _throttle(self) -> None:
        interval = max(0.0, float(self.config.sleep_interval or 0.0))
        if interval <= 0:
            return
        with self._throttle_lock:
            now = self._monotonic()
            if self._last_request is not None:
                wait = interval - (now - self._last_request)
                if wait > 0:
                    self._sleep(wait)
            self._last_request = self._monotonic()

    def _request(self, call: Callable[[], Any], *, what: str) -> Any:
        attempts = max(0, int(self.config.retry))
        last_error: Optional[MetadataError] = None
        for attempt in range(attempts + 1):
            self._throttle()
            try:
                return call()
            except MetadataError as err:
                last_error = err
                if not err.retryable or attempt >= attempts:
                    raise
                backoff = min(5.0, 0.5 * (2 ** attempt))
                self._sleep(backoff)
        # 理论不可达；保留兜底
        raise last_error or MetadataError(f"{what}失败")

    def product(self, workno: str, *, locale: Optional[str] = None) -> Dict[str, Any]:
        workno = normalize_workno(workno)
        locale = locale or self.config.locale
        if self.cache is not None:
            cached = self.cache.get(workno, locale)
            if cached is not None:
                return cached
        product = self._request(
            lambda: self.client.product(workno, locale=locale),
            what="获取作品信息",
        )
        if self.cache is not None:
            self.cache.put(workno, locale, product, ttl_days=self.config.cache_ttl_days)
        return product

    def download(self, url: str) -> bytes:
        if not url:
            raise MetadataError("封面地址为空", retryable=False)
        return self._request(lambda: self.client.download(url), what="下载封面")

    # ---- 业务 ----------------------------------------------------------
    def editions(self, rjcode: str) -> Dict[str, Optional[str]]:
        product = self.product(rjcode)
        return parse_language_editions(product)

    def fetch(self, workno: str, *, locale: Optional[str] = None) -> WorkMetadata:
        locale = locale or self.config.locale
        return parse_product(self.product(workno, locale=locale), locale=locale)

    def resolve(
        self,
        rjcode: str,
        *,
        title_order: Sequence[str] = (),
        rjcode_order: Sequence[str] = (),
    ) -> WorkMetadata:
        """按语言优先级选标题版本与 RJ 号版本；标题语言决定请求的 locale。"""
        rjcode = normalize_workno(rjcode)
        base_product = self.product(rjcode)
        editions = parse_language_editions(base_product)

        title_lang = next((key for key in title_order if editions.get(key)), None)
        title_workno = editions.get(title_lang) if title_lang else None
        prefer_title = title_workno or rjcode

        rj_lang = next((key for key in rjcode_order if editions.get(key)), None)
        prefer_rj = (editions.get(rj_lang) if rj_lang else None) or rjcode

        same_locale = (title_lang or self.config.locale) == self.config.locale
        if prefer_title == rjcode and same_locale:
            metadata = parse_product(base_product, locale=self.config.locale)
        else:
            metadata = self.fetch(prefer_title, locale=title_lang or self.config.locale)
        metadata = replace(metadata, rjcode=prefer_rj)

        ja_workno = editions.get("ja_jp")
        if ja_workno and ja_workno.upper() != prefer_title.upper():
            try:
                ja_metadata = self.fetch(ja_workno, locale="ja_jp")
            except MetadataError:
                ja_metadata = None
            if ja_metadata is not None and ja_metadata.maker_name:
                # 修翻译版社团名被汉化组替换的问题
                metadata = replace(metadata, maker_name=ja_metadata.maker_name)
        return metadata

    @staticmethod
    def pick_language(editions: Dict[str, Optional[str]], order: Sequence[str]) -> Optional[str]:
        for key in order:
            if editions.get(key):
                return key
        return None

    def warm_cache(self, worknos: Sequence[str], *, locale: Optional[str] = None) -> List[str]:
        """预取；返回失败的 workno 列表，不抛异常，方便设置页/CLI 使用。"""
        failed: List[str] = []
        for workno in worknos:
            try:
                self.product(workno, locale=locale)
            except MetadataError:
                failed.append(workno)
        return failed
