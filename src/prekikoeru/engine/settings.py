"""把 Web 传来的设置补丁写回 AppConfig。

一步到位：类型转换 → 取值校验 → 写回 → resolve_paths。任何一项不合法都整批拒绝，
不做「能写多少写多少」，否则界面显示的和落盘的就对不上了。
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Tuple

from prekikoeru.core.config import AppConfig, FilterRule, resolve_paths

CLEANUP_CHOICES = {"recycle", "permanent", "keep"}
STRATEGY_CHOICES = {"auto", "single", "parallel"}
ENCODING_CHOICES = {"auto", "utf-8", "shift_jis"}
THEME_CHOICES = {"system", "light", "dark"}
LOG_CHOICES = {"debug", "info", "warning", "error"}


class SettingsError(ValueError):
    def __init__(self, field: str, message: str) -> None:
        super().__init__(f"{field}: {message}")
        self.field = field
        self.message = message


def _as_bool(field: str, value: Any) -> bool:
    if isinstance(value, bool):
        return value
    raise SettingsError(field, "需要布尔值")


def _as_int(field: str, value: Any, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as err:
        raise SettingsError(field, "需要整数") from err
    if not low <= number <= high:
        raise SettingsError(field, f"需要在 {low}–{high} 之间")
    return number


def _as_float(field: str, value: Any, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as err:
        raise SettingsError(field, "需要数字") from err
    if not low <= number <= high:
        raise SettingsError(field, f"需要在 {low}–{high} 之间")
    return number


def _as_text(field: str, value: Any, *, multiline: bool = False) -> str:
    if not isinstance(value, str):
        raise SettingsError(field, "需要字符串")
    if not multiline and ("\n" in value or "\r" in value):
        raise SettingsError(field, "不能包含换行")
    return value


def _as_choice(field: str, value: Any, choices: Iterable[str]) -> str:
    text = _as_text(field, value)
    allowed = set(choices)
    if text not in allowed:
        raise SettingsError(field, "取值不在允许范围：" + " / ".join(sorted(allowed)))
    return text


def _as_list(field: str, value: Any) -> List[str]:
    if isinstance(value, str):
        items = [part.strip() for part in re.split(r"[,\s]+", value) if part.strip()]
        return items
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    raise SettingsError(field, "需要字符串列表")


def _as_mmt(field: str, value: Any) -> str:
    """MT 的 -mmt：'default' 或 1–16 的整数字符串。"""
    if isinstance(value, bool):
        raise SettingsError(field, "需要 default 或 1–16 的整数")
    text = str(value).strip()
    if text.lower() == "default":
        return "default"
    try:
        number = int(text)
    except (TypeError, ValueError) as err:
        raise SettingsError(field, "需要 default 或 1–16 的整数") from err
    if not 1 <= number <= 16:
        raise SettingsError(field, "需要在 1–16 之间")
    return str(number)


def _as_tags_order(field: str, value: Any) -> List[Any]:
    """标签排序/替换：允许字符串，也允许 [原标签, 替换名] 对。

    Web 端之前把它当普通字符串列表，保存时会把嵌套对 stringify 成
    "['标签2', '替换2']"。这里显式保留 pair，并兼容 "原标签 => 替换名" 行。
    """
    if isinstance(value, str):
        raw_items: List[Any] = value.splitlines()
    elif isinstance(value, list):
        raw_items = value
    else:
        raise SettingsError(field, "需要标签列表")
    items: List[Any] = []
    for raw in raw_items:
        if isinstance(raw, (list, tuple)):
            if len(raw) != 2:
                raise SettingsError(field, "标签替换必须是 [原标签, 替换名]")
            source, replacement = str(raw[0]).strip(), str(raw[1]).strip()
            if source:
                items.append([source, replacement])
            continue
        text = str(raw).strip()
        if not text:
            continue
        if "=>" in text:
            source, replacement = text.split("=>", 1)
            source = source.strip()
            if source:
                items.append([source, replacement.strip()])
        else:
            items.append(text)
    return items


def _as_rules(field: str, value: Any) -> List[FilterRule]:
    if not isinstance(value, list):
        raise SettingsError(field, "需要规则列表")
    rules: List[FilterRule] = []
    for index, raw in enumerate(value):
        if not isinstance(raw, dict):
            raise SettingsError(field, f"第 {index + 1} 条不是对象")
        pattern = str(raw.get("pattern", ""))
        if not pattern.strip():
            continue
        try:
            re.compile(pattern)
        except re.error as err:
            raise SettingsError(field, f"第 {index + 1} 条正则无效：{err}") from err
        rules.append(
            FilterRule(
                enabled=bool(raw.get("enabled", True)),
                pattern=pattern,
                description=str(raw.get("description", "")),
            )
        )
    return rules


def apply_settings(config: AppConfig, patch: Dict[str, Any]) -> AppConfig:
    """就地更新 config；patch 里的键都是 settings_dict() 的驼峰名。"""
    if not isinstance(patch, dict):
        raise SettingsError("settings", "需要对象")

    unknown = sorted(set(patch) - set(_FIELDS))
    if unknown:
        raise SettingsError("settings", "未知字段：" + ", ".join(unknown))

    # 先全部校验完再落值，避免改一半
    staged: Dict[str, Any] = {}
    for key, raw in patch.items():
        staged[key] = _FIELDS[key](key, raw)

    for key, value in staged.items():
        _WRITE[key](config, value)

    resolve_paths(config)
    return config


# ---- 字段表 -----------------------------------------------------------
def _text(key: str):
    return lambda name, raw: _as_text(name, raw)


def _multiline(key: str):
    return lambda name, raw: _as_text(name, raw, multiline=True)


_FIELDS = {
    "output": _text("output"),
    "recycle": _text("recycle"),
    "deletionMode": lambda n, v: _as_choice(n, v, CLEANUP_CHOICES),
    "afterExtract": lambda n, v: _as_bool(n, v),
    "afterInner": lambda n, v: _as_bool(n, v),
    "sevenzip": _text("sevenzip"),
    "parallel": lambda n, v: _as_int(n, v, 1, 32),
    "strategy": lambda n, v: _as_choice(n, v, STRATEGY_CHOICES),
    "encoding": lambda n, v: _as_choice(n, v, ENCODING_CHOICES),
    "taskWorkers": lambda n, v: _as_int(n, v, 1, 8),
    "globalLimit": lambda n, v: _as_int(n, v, 1, 16),
    "parallelEncrypted": lambda n, v: _as_bool(n, v),
    "classification": lambda n, v: _as_bool(n, v),
    "mtExclusive": lambda n, v: _as_bool(n, v),
    "stParallel": lambda n, v: _as_int(n, v, 1, 6),
    "ioParallel": lambda n, v: _as_int(n, v, 1, 6),
    # 兼容 V2.1 预览版前端/脚本的旧字段名
    "ioShared": lambda n, v: _as_int(n, v, 1, 6),
    "mmtMt": lambda n, v: _as_mmt(n, v),
    "mmtSt": lambda n, v: _as_mmt(n, v),
    "probeTimeout": lambda n, v: _as_float(n, v, 1, 3600),
    "noOutputTimeout": lambda n, v: _as_float(n, v, 1, 86400),
    "avgFileMb": lambda n, v: _as_float(n, v, 0, 1_000_000),
    "ratio": lambda n, v: _as_float(n, v, 0, 100),
    "forceParallelMb": lambda n, v: _as_float(n, v, 0, 1_000_000),
    "stego": lambda n, v: _as_bool(n, v),
    "stegoExt": lambda n, v: _as_list(n, v),
    "filterDirs": lambda n, v: _as_bool(n, v),
    "filterMatch": lambda n, v: _as_choice(n, v, {"relative", "name"}),
    "preRules": lambda n, v: _as_rules(n, v),
    "postRules": lambda n, v: _as_rules(n, v),
    "template": _multiline("template"),
    "dateFormat": _text("dateFormat"),
    "delimiter": _multiline("delimiter"),
    "cvLeft": _text("cvLeft"),
    "cvRight": _text("cvRight"),
    "excludeBracketed": lambda n, v: _as_bool(n, v),
    "fullwidth": lambda n, v: _as_bool(n, v),
    "makeIcon": lambda n, v: _as_bool(n, v),
    "removeJpg": lambda n, v: _as_bool(n, v),
    "tagsMax": lambda n, v: _as_int(n, v, 0, 200),
    "tagsOrder": lambda n, v: _as_tags_order(n, v),
    "scanDepth": lambda n, v: _as_int(n, v, 0, 20),
    "separateForeignInner": lambda n, v: _as_bool(n, v),
    "titleOrder": lambda n, v: _as_list(n, v),
    "rjOrder": lambda n, v: _as_list(n, v),
    "locale": _text("locale"),
    "proxy": _text("proxy"),
    "connectTimeout": lambda n, v: _as_float(n, v, 1, 600),
    "readTimeout": lambda n, v: _as_float(n, v, 1, 600),
    "sleepInterval": lambda n, v: _as_float(n, v, 0, 60),
    "retry": lambda n, v: _as_int(n, v, 0, 20),
    "cacheTtl": lambda n, v: _as_int(n, v, 0, 3650),
    "blacklist": lambda n, v: _as_list(n, v),
    "theme": lambda n, v: _as_choice(n, v, THEME_CHOICES),
    "logLevel": lambda n, v: _as_choice(n, v, LOG_CHOICES),
    "autoNext": lambda n, v: _as_bool(n, v),
}


def _set(path: Tuple[str, ...]):
    def writer(config: AppConfig, value: Any) -> None:
        target: Any = config
        for name in path[:-1]:
            target = getattr(target, name)
        setattr(target, path[-1], value)

    return writer


_WRITE = {
    "output": _set(("paths", "output")),
    "recycle": _set(("paths", "recycle")),
    "deletionMode": _set(("deletion", "mode")),
    "afterExtract": _set(("deletion", "after_extract")),
    "afterInner": _set(("deletion", "after_inner")),
    "sevenzip": _set(("extraction", "sevenzip_path")),
    "parallel": _set(("extraction", "max_parallel")),
    "strategy": _set(("extraction", "strategy")),
    "encoding": _set(("extraction", "encoding")),
    "taskWorkers": _set(("extraction", "task_workers")),
    "globalLimit": _set(("extraction", "global_7z_limit")),
    "parallelEncrypted": _set(("extraction", "parallel_encrypted")),
    "classification": _set(("extraction", "classification", "enabled")),
    "mtExclusive": _set(("extraction", "classification", "mt_exclusive")),
    "stParallel": _set(("extraction", "classification", "st_parallel")),
    "ioParallel": _set(("extraction", "classification", "io_parallel")),
    "ioShared": _set(("extraction", "classification", "io_parallel")),
    "mmtMt": _set(("extraction", "classification", "mmt_mt")),
    "mmtSt": _set(("extraction", "classification", "mmt_st")),
    "probeTimeout": _set(("extraction", "timeout", "probe_seconds")),
    "noOutputTimeout": _set(("extraction", "timeout", "no_output_seconds")),
    "avgFileMb": _set(("extraction", "thresholds", "avg_file_mb")),
    "ratio": _set(("extraction", "thresholds", "compression_ratio")),
    "forceParallelMb": _set(("extraction", "thresholds", "force_parallel_mb")),
    "stego": _set(("extraction", "stego", "enabled")),
    "stegoExt": _set(("extraction", "stego", "extensions")),
    "filterDirs": _set(("filters", "filter_dirs")),
    "filterMatch": _set(("filters", "match")),
    "preRules": _set(("filters", "pre")),
    "postRules": _set(("filters", "post")),
    "template": _set(("renaming", "template")),
    "dateFormat": _set(("renaming", "date_format")),
    "delimiter": _set(("renaming", "delimiter")),
    "cvLeft": _set(("renaming", "cv_left")),
    "cvRight": _set(("renaming", "cv_right")),
    "excludeBracketed": _set(("renaming", "exclude_bracketed")),
    "fullwidth": _set(("renaming", "fullwidth_illegal")),
    "makeIcon": _set(("renaming", "make_icon")),
    "removeJpg": _set(("renaming", "remove_jpg")),
    "tagsMax": _set(("renaming", "tags_max")),
    "tagsOrder": _set(("renaming", "tags_order")),
    "scanDepth": _set(("renaming", "scan_depth")),
    "separateForeignInner": _set(("renaming", "separate_foreign_inner")),
    "titleOrder": _set(("renaming", "title_language_order")),
    "rjOrder": _set(("renaming", "rjcode_language_order")),
    "locale": _set(("metadata", "locale")),
    "proxy": _set(("metadata", "proxy")),
    "connectTimeout": _set(("metadata", "connect_timeout")),
    "readTimeout": _set(("metadata", "read_timeout")),
    "sleepInterval": _set(("metadata", "sleep_interval")),
    "retry": _set(("metadata", "retry")),
    "cacheTtl": _set(("metadata", "cache_ttl_days")),
    "blacklist": _set(("blacklist",)),
    "theme": _set(("ui", "theme")),
    "logLevel": _set(("ui", "log_level")),
    "autoNext": _set(("ui", "auto_next")),
}
