from __future__ import annotations

import re
from typing import Dict, Optional, Tuple

from prekikoeru.core.config import RenamingConfig
from prekikoeru.core.postprocess import TemplateError
from prekikoeru.core.rename import build_new_name

SAMPLE_METADATA: Dict = {
    "rjcode": "RJ123456",
    "maker_id": "RG01234",
    "maker_name": "サークル例",
    "work_name": "【特価】サンプル作品【KU100】",
    "release_date": "2025-03-04",
    "tags": ["ASMR", "バイノーラル", "癒し"],
    "cvs": ["CV あ", "CV い"],
}


def preview_rename(
    config: RenamingConfig,
    metadata: Optional[Dict] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """返回 (预览名, 错误信息)，设置页实时预览用。"""
    try:
        return build_new_name(dict(metadata or SAMPLE_METADATA), config), None
    except TemplateError as err:
        return None, str(err)
    except Exception as err:  # noqa: BLE001 - 预览不能把设置页弄崩
        return None, f"预览失败：{err}"


def filter_error(pattern: str) -> Optional[str]:
    if not pattern:
        return "正则不能为空"
    try:
        re.compile(pattern, re.IGNORECASE)
    except re.error as err:
        return f"正则无效：{err}"
    return None


def match_filter(pattern: str, relative_path: str) -> bool:
    """与后置过滤同语义：相对路径、IGNORECASE、search。"""
    error = filter_error(pattern)
    if error is not None:
        return False
    return bool(re.search(pattern, relative_path, re.IGNORECASE))
