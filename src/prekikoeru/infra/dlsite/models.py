from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from prekikoeru.infra.dlsite.errors import MetadataError

_WORKNO = re.compile(r"^[RBV]J(?:\d{6}|\d{8})$", re.IGNORECASE)
_LANG_MAP = {
    "JPN": "ja_jp",
    "CHI_HANS": "zh_cn",
    "CHI_HANT": "zh_tw",
}
_AGE_MAP = {1: "GEN", 2: "R15", 3: "ADL"}


def normalize_workno(value: str) -> str:
    workno = (value or "").strip().upper()
    if not _WORKNO.match(workno):
        raise MetadataError(f"无效的作品编号：{value!r}", retryable=False)
    return workno


def _clean_list(value: Any) -> List[str]:
    result: List[str] = []
    for item in value or []:
        text = str(item).strip()
        if text and text not in result:
            result.append(text)
    return result


def _cover_url(image: Any) -> str:
    if isinstance(image, dict):
        url = str(image.get("url") or "")
    else:
        url = str(image or "")
    url = url.strip()
    if url.startswith("//"):
        return "https:" + url
    if url and not url.startswith(("http://", "https://")):
        return "https:" + url
    return url


def _release_date(product: Dict[str, Any]) -> str:
    for key in ("regist_date", "release_date", "open_date"):
        value = str(product.get(key) or "").strip()
        if value:
            return value[:10]
    return ""


@dataclass(frozen=True)
class WorkMetadata:
    rjcode: str
    work_name: str = ""
    maker_id: str = ""
    maker_name: str = ""
    release_date: str = ""  # YYYY-MM-DD
    series_id: Optional[str] = None
    series_name: Optional[str] = None
    age_category: str = ""
    tags: List[str] = field(default_factory=list)
    cvs: List[str] = field(default_factory=list)
    cover_url: str = ""
    locale: str = "ja_jp"

    def to_template_values(self) -> Dict[str, Any]:
        return {
            "rjcode": self.rjcode,
            "maker_id": self.maker_id,
            "maker_name": self.maker_name,
            "work_name": self.work_name,
            "release_date": self.release_date,
            "series_id": self.series_id or "",
            "series_name": self.series_name or "",
            "age_category": self.age_category,
            "tags": list(self.tags),
            "cvs": list(self.cvs),
            "cover_url": self.cover_url,
        }


def parse_product(product: Dict[str, Any], *, locale: str = "ja_jp") -> WorkMetadata:
    """把 product.json 的单项映射成 WorkMetadata；字段缺失时降级而不是崩溃。"""
    if not isinstance(product, dict):
        raise MetadataError("DLsite 返回的数据不是对象", retryable=False)
    workno = str(product.get("workno") or "").strip().upper()
    if not workno:
        raise MetadataError("DLsite 返回的数据缺少 workno", retryable=False)

    age = product.get("age_category")
    if isinstance(age, str) and age.upper() in ("GEN", "R15", "ADL"):
        age_category = age.upper()
    else:
        try:
            age_category = _AGE_MAP.get(int(age), "")  # type: ignore[arg-type]
        except (TypeError, ValueError):
            age_category = ""

    tags: List[str] = []
    for genre in product.get("genres") or []:
        if isinstance(genre, dict):
            name = str(genre.get("name") or "").strip()
        else:
            name = str(genre or "").strip()
        if name and name not in tags:
            tags.append(name)

    cvs: List[str] = []
    creaters = product.get("creaters")
    if isinstance(creaters, dict):
        for cv in creaters.get("voice_by") or []:
            name = str(cv.get("name") if isinstance(cv, dict) else cv).strip()
            if name and name not in cvs:
                cvs.append(name)

    return WorkMetadata(
        rjcode=workno,
        work_name=str(product.get("work_name") or "").strip(),
        maker_id=str(product.get("maker_id") or "").strip(),
        maker_name=str(product.get("maker_name") or "").strip(),
        release_date=_release_date(product),
        series_id=(str(product["series_id"]).strip() or None) if product.get("series_id") else None,
        series_name=(str(product["series_name"]).strip() or None) if product.get("series_name") else None,
        age_category=age_category,
        tags=tags,
        cvs=cvs,
        cover_url=_cover_url(product.get("image_main")),
        locale=locale,
    )


def parse_language_editions(product: Dict[str, Any]) -> Dict[str, Optional[str]]:
    """解析作品的各语言版本 workno（旧 getLanguageEdition 行为）。"""
    result: Dict[str, Optional[str]] = {"ja_jp": None, "zh_cn": None, "zh_tw": None}
    if not isinstance(product, dict):
        return result
    current = str(product.get("workno") or "").strip().upper()
    editions = [e for e in (product.get("language_editions") or []) if isinstance(e, dict)]
    ordered = [e for e in editions if str(e.get("workno") or "").strip().upper() == current] + editions

    seen = set()
    for edition in ordered:
        workno = str(edition.get("workno") or "").strip().upper()
        if not workno or workno in seen:
            continue
        seen.add(workno)
        key = _LANG_MAP.get(str(edition.get("lang") or "").upper())
        if key and result[key] is None:
            result[key] = workno

    if not result["ja_jp"] and any(result[key] for key in ("zh_cn", "zh_tw")):
        translation = product.get("translation_info")
        if isinstance(translation, dict):
            original = str(translation.get("original_workno") or "").strip().upper()
            if original:
                result["ja_jp"] = original
    return result
