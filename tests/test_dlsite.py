from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.core.config import MetadataConfig  # noqa: E402
from prekikoeru.infra.dlsite.cache import MetadataCache  # noqa: E402
from prekikoeru.infra.dlsite.client import DlsiteClient, HttpStatusError, TransportError  # noqa: E402
from prekikoeru.infra.dlsite.errors import MetadataError, MetadataNotFound  # noqa: E402
from prekikoeru.infra.dlsite.models import (  # noqa: E402
    normalize_workno,
    parse_language_editions,
    parse_product,
)
from prekikoeru.infra.dlsite.service import MetadataService  # noqa: E402


def product(
    workno="RJ123456",
    *,
    work_name="作品名",
    maker_name="社团",
    age=3,
    editions=None,
    translation=None,
):
    data = {
        "workno": workno,
        "work_name": work_name,
        "maker_id": "RG01234",
        "maker_name": maker_name,
        "regist_date": "2025-03-04 00:00:00",
        "series_id": None,
        "series_name": None,
        "age_category": age,
        "genres": [{"name": "タグA"}, {"name": "タグB"}],
        "creaters": {"voice_by": [{"name": "CV1"}, {"name": "CV2"}]},
        "image_main": {"url": "//img.dlsite.jp/cover.jpg"},
    }
    if editions is not None:
        data["language_editions"] = editions
    if translation is not None:
        data["translation_info"] = translation
    return data


class FakeTransport:
    def __init__(self, products=None, *, failures=None, image=b"img"):
        self.products = {key.upper(): value for key, value in (products or {}).items()}
        self.failures = list(failures or [])
        self.image = image
        self.calls = []

    def get_json(self, url, *, params=None, headers=None, timeout=None):
        params = params or {}
        workno = str(params.get("workno") or "").upper()
        self.calls.append((workno, params.get("locale")))
        if self.failures:
            failure = self.failures.pop(0)
            if failure is not None:
                raise failure
        if workno not in self.products:
            raise HttpStatusError(404, url, "Not Found")
        return [self.products[workno]]

    def get_bytes(self, url, *, headers=None, timeout=None):
        self.calls.append(("image", url))
        return self.image

    def close(self):
        pass


class ParseProductTest(unittest.TestCase):
    def test_maps_fields(self):
        metadata = parse_product(product(), locale="zh_cn")
        self.assertEqual(metadata.rjcode, "RJ123456")
        self.assertEqual(metadata.work_name, "作品名")
        self.assertEqual(metadata.maker_id, "RG01234")
        self.assertEqual(metadata.maker_name, "社团")
        self.assertEqual(metadata.release_date, "2025-03-04")
        self.assertEqual(metadata.age_category, "ADL")
        self.assertEqual(metadata.tags, ["タグA", "タグB"])
        self.assertEqual(metadata.cvs, ["CV1", "CV2"])
        self.assertEqual(metadata.cover_url, "https://img.dlsite.jp/cover.jpg")
        self.assertEqual(metadata.locale, "zh_cn")

    def test_missing_optional_fields(self):
        raw = {"workno": "RJ999999", "work_name": "x"}
        metadata = parse_product(raw)
        self.assertEqual(metadata.age_category, "")
        self.assertEqual(metadata.tags, [])
        self.assertEqual(metadata.cvs, [])
        self.assertEqual(metadata.cover_url, "")

    def test_missing_workno_raises(self):
        with self.assertRaises(MetadataError):
            parse_product({"work_name": "x"})

    def test_age_category_string_passthrough(self):
        metadata = parse_product(product(age="GEN"))
        self.assertEqual(metadata.age_category, "GEN")


class LanguageEditionTest(unittest.TestCase):
    def test_maps_known_languages_and_dedupes(self):
        raw = product(
            editions=[
                {"workno": "RJ123456", "lang": "JPN"},
                {"workno": "RJ200001", "lang": "CHI_HANS"},
                {"workno": "RJ300001", "lang": "CHI_HANT"},
                {"workno": "RJ200001", "lang": "CHI_HANS"},
                {"workno": "RJ400001", "lang": "KOR"},
            ]
        )
        editions = parse_language_editions(raw)
        self.assertEqual(editions["ja_jp"], "RJ123456")
        self.assertEqual(editions["zh_cn"], "RJ200001")
        self.assertEqual(editions["zh_tw"], "RJ300001")

    def test_falls_back_to_original_workno(self):
        raw = product(
            workno="RJ200001",
            editions=[{"workno": "RJ200001", "lang": "CHI_HANS"}],
            translation={"original_workno": "RJ123456"},
        )
        editions = parse_language_editions(raw)
        self.assertEqual(editions["ja_jp"], "RJ123456")
        self.assertEqual(editions["zh_cn"], "RJ200001")

    def test_empty(self):
        editions = parse_language_editions(product())
        self.assertEqual(editions, {"ja_jp": None, "zh_cn": None, "zh_tw": None})


class ServiceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cache_path = Path(self._tmp.name) / "cache.db"
        self.config = MetadataConfig(
            locale="zh_cn",
            sleep_interval=0,
            retry=0,
            cache_ttl_days=30,
        )
        self.sleeps = []

    def service(self, transport, *, cache=None, config=None):
        return MetadataService(
            DlsiteClient(transport),
            config or self.config,
            cache=cache,
            sleep=self.sleeps.append,
        )

    def test_caches_second_fetch(self):
        transport = FakeTransport({"RJ123456": product()})
        cache = MetadataCache(self.cache_path)
        service = self.service(transport, cache=cache)

        first = service.fetch("RJ123456")
        second = service.fetch("rj123456")
        self.assertEqual(first.work_name, second.work_name)
        self.assertEqual(len(transport.calls), 1)
        cache.purge_expired()
        self.assertIsNotNone(cache.get("RJ123456", "zh_cn"))

    def test_retries_transient_failure_with_backoff(self):
        transport = FakeTransport(
            {"RJ123456": product()},
            failures=[HttpStatusError(500, "u"), HttpStatusError(503, "u")],
        )
        config = MetadataConfig(locale="zh_cn", sleep_interval=0, retry=2)
        service = self.service(transport, config=config)

        metadata = service.fetch("RJ123456")
        self.assertEqual(metadata.rjcode, "RJ123456")
        self.assertEqual(len(transport.calls), 3)
        self.assertEqual(self.sleeps, [0.5, 1.0])

    def test_not_found_is_not_retried(self):
        transport = FakeTransport({})
        service = self.service(transport)
        with self.assertRaises(MetadataNotFound):
            service.fetch("RJ123456")
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(self.sleeps, [])

    def test_network_error_is_retried(self):
        transport = FakeTransport(
            {"RJ123456": product()},
            failures=[TransportError("boom")],
        )
        config = MetadataConfig(locale="ja_jp", sleep_interval=0, retry=1)
        service = self.service(transport, config=config)
        metadata = service.fetch("RJ123456")
        self.assertEqual(metadata.rjcode, "RJ123456")
        self.assertEqual(len(transport.calls), 2)

    def test_throttle_sleeps_between_requests(self):
        transport = FakeTransport({"RJ123456": product(), "RJ123457": product("RJ123457")})
        config = MetadataConfig(locale="ja_jp", sleep_interval=1.5, retry=0)
        clock = [0.0]

        def sleep(seconds):
            self.sleeps.append(seconds)
            clock[0] += seconds

        service = MetadataService(
            DlsiteClient(transport),
            config,
            sleep=sleep,
            monotonic=lambda: clock[0],
        )
        service.fetch("RJ123456")
        service.fetch("RJ123457")
        self.assertEqual(self.sleeps, [1.5])

    def test_resolve_prefers_language_versions(self):
        ja = product(
            workno="RJ123456",
            work_name="日本語タイトル",
            maker_name="日文社团",
            editions=[
                {"workno": "RJ123456", "lang": "JPN"},
                {"workno": "RJ200001", "lang": "CHI_HANS"},
            ],
        )
        zh = product(
            workno="RJ200001",
            work_name="中文标题",
            maker_name="汉化组",
        )
        transport = FakeTransport({"RJ123456": ja, "RJ200001": zh})
        service = self.service(transport)

        metadata = service.resolve(
            "RJ123456",
            title_order=("zh_cn", "ja_jp"),
            rjcode_order=("ja_jp",),
        )
        self.assertEqual(metadata.work_name, "中文标题")
        self.assertEqual(metadata.rjcode, "RJ123456")
        self.assertEqual(metadata.maker_name, "日文社团")
        self.assertEqual(
            transport.calls,
            [("RJ123456", "zh_cn"), ("RJ200001", "zh_cn"), ("RJ123456", "ja_jp")],
        )

    def test_resolve_without_editions_uses_input_code(self):
        transport = FakeTransport({"RJ123456": product()})
        service = self.service(transport)
        metadata = service.resolve(
            "RJ123456",
            title_order=("zh_cn",),
            rjcode_order=("ja_jp",),
        )
        self.assertEqual(metadata.rjcode, "RJ123456")
        self.assertEqual(len(transport.calls), 1)

    def test_invalid_workno_rejected_before_network(self):
        transport = FakeTransport({})
        service = self.service(transport)
        with self.assertRaises(MetadataError):
            service.fetch("not-a-code")
        self.assertEqual(transport.calls, [])

    def test_download_uses_client(self):
        transport = FakeTransport({}, image=b"cover-bytes")
        service = self.service(transport)
        self.assertEqual(service.download("https://example/cover.jpg"), b"cover-bytes")


class WorknoTest(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize_workno(" rj123456 "), "RJ123456")
        self.assertEqual(normalize_workno("BJ12345678"), "BJ12345678")
        for bad in ("RJ12345", "RJ1234567", "XX123456", ""):
            with self.assertRaises(MetadataError):
                normalize_workno(bad)


if __name__ == "__main__":
    unittest.main()
