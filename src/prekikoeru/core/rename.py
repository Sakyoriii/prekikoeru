from __future__ import annotations

import re
from datetime import date, datetime
from typing import Dict, Iterable, List, Optional

from prekikoeru.core.config import RenamingConfig
from prekikoeru.core.postprocess import TemplateError, format_name

_PROMO_TAGS = (
    "特価|限定|特典|記念|割引|円|附赠|附加|"
    "中文版|日文版|繁体中文版|简体中文版|簡体中文版|中文音声|简中字幕版|"
    "KU100|ハイレゾ|96kHz/24bit|立体音響|バイノーラル|フォーリーサウンド"
)
_BRACKETED = re.compile(rf"[【\[](?:[^】\]]*(?:{_PROMO_TAGS})[^】\]]*)[】\]]")
_RESERVED_RE = re.compile(r'[<>:"/\\|?*]')
_RESERVED = str.maketrans(
    r'\/:*?"<>|',
    "＼／：＊？＂＜＞｜",
)


def _tags(metadata: Dict, config: RenamingConfig) -> List[str]:
    tags = [str(tag) for tag in (metadata.get("tags") or [])]
    ordered: List[str] = []
    used = set()
    for item in config.tags_order:
        if isinstance(item, str) and item in tags and item not in used:
            ordered.append(item)
            used.add(item)
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            source, replacement = item
            if source in tags and source not in used:
                ordered.append(str(replacement))
                used.add(source)
    for tag in tags:
        if tag not in used:
            ordered.append(tag)
    if config.tags_max and config.tags_max > 0:
        ordered = ordered[: config.tags_max]
    return ordered


def _release_date(value) -> object:
    if isinstance(value, (date, datetime)):
        return value
    if isinstance(value, str) and value:
        for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
            try:
                return datetime.strptime(value, fmt).date()
            except ValueError:
                continue
    return value or ""


def build_new_name(metadata: Dict, config: RenamingConfig) -> str:
    values = dict(metadata)
    work_name = str(values.get("work_name") or "")
    if config.exclude_bracketed:
        work_name = _BRACKETED.sub("", work_name).strip()
    values["work_name"] = work_name
    values["release_date"] = _release_date(values.get("release_date"))
    if (
        isinstance(values["release_date"], (date, datetime))
        and config.date_format
        and re.search(r"\{release_date\}", config.template)
    ):
        # 旧配置的 date_format 只作用于不带格式说明的 {release_date}
        values["release_date"] = values["release_date"].strftime(config.date_format)
    values["tags"] = config.delimiter.join(_tags(values, config))
    values["cv_list"] = (
        config.cv_left + config.delimiter.join(str(cv) for cv in values.get("cvs") or []) + config.cv_right
        if values.get("cvs")
        else ""
    )
    try:
        name = format_name(
            config.template,
            values,
            delimiter=config.delimiter,
            cv_left=config.cv_left,
            cv_right=config.cv_right,
        )
    except TemplateError:
        raise
    if config.fullwidth_illegal:
        name = name.translate(_RESERVED)
        name = name.replace("/", "／").replace("\\", "＼")
    else:
        name = _RESERVED_RE.sub("", name)
    name = name.strip().strip(".")
    if not name:
        name = str(values.get("rjcode") or "archive")
    return name[:180]


def unique_name(base: str, existing: Iterable[str]) -> str:
    existing_set = set(existing)
    if base not in existing_set:
        return base
    index = 2
    while f"{base} ({index})" in existing_set:
        index += 1
    return f"{base} ({index})"
