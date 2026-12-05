from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from string import Formatter
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    import yaml
except ImportError:  # pragma: no cover - 运行环境缺依赖时给出可读错误
    yaml = None

CONFIG_VERSION = 3
# 并行解压总开关的哨兵值：avg_file_mb >= 它即“恒串行”。
# Web/Qt 前端的“并行解压”开关关闭时把 avg_file_mb 写成这个值（不改后端字段）。
PARALLEL_OFF_MB = 1_000_000.0
_TEMPLATE_FIELDS = {
    "rjcode",
    "maker_id",
    "maker_name",
    "work_name",
    "release_date",
    "cv_list",
    "tags",
}
_OLD_TEMPLATE_TOKENS = {
    "cv_list_str": "cv_list",
    "tags_list_str": "tags",
    "rjcode": "rjcode",
    "maker_id": "maker_id",
    "maker_name": "maker_name",
    "work_name": "work_name",
    "release_date": "release_date",
}


class ConfigError(ValueError):
    pass


@dataclass
class PathsConfig:
    output: str = "output"
    recycle: str = "recycle"
    temp: Optional[str] = None


@dataclass
class DeletionConfig:
    mode: str = "recycle"  # recycle | permanent | keep
    after_extract: bool = False
    after_inner: bool = True


@dataclass
class ThresholdsConfig:
    """按条目并行的触发条件：条目数 ≥ 4（见 pipeline.MIN_PARALLEL_ENTRIES）
    且平均条目大小 ≥ avg_file_mb；avg_file_mb 设成 1000000 即“总开关关闭”。

    后两个字段仅保留旧配置兼容，已不参与决策（2026-11-23 起）。
    """

    avg_file_mb: float = 4.0
    compression_ratio: float = 50.0  # 已废弃：仅兼容旧配置
    force_parallel_mb: float = 200.0  # 已废弃：仅兼容旧配置


@dataclass
class TimeoutConfig:
    probe_seconds: float = 60.0
    no_output_seconds: float = 600.0


@dataclass
class StegoConfig:
    enabled: bool = True
    extensions: List[str] = field(default_factory=lambda: ["mp4", "mkv"])


@dataclass
class ClassificationConfig:
    """按包结构分类（MT/ST/IO），决定单包并行度、-mmt 和解压门。"""

    enabled: bool = True
    mt_exclusive: bool = True
    # 上限值，不是固定并行度；实际 P = min(V2 自动 P, 上限, M, cores-2)
    st_parallel: int = 6
    io_parallel: int = 6
    mmt_mt: str = "default"  # default | "1".."16"
    # ST/IO 默认沿用 V2（不传 -mmt）；保守预设设 "1"
    mmt_st: str = "default"


@dataclass
class ExtractionConfig:
    sevenzip_path: str = "auto"
    max_parallel: int = 6
    strategy: str = "auto"  # auto | single | parallel
    encoding: str = "auto"  # auto(ZIP 乱码时回退 932) | utf-8 | shift_jis
    # 顶层任务 worker 数 N；启动配置，改后重启生效
    task_workers: int = 2
    # 全局同时运行的 7z 数上限 M；固定，不做运行中缩容
    global_7z_limit: int = 6
    # 加密包：密码校验通过后也允许按条目并行（extract.py 先试最小条目）
    parallel_encrypted: bool = True
    classification: ClassificationConfig = field(default_factory=ClassificationConfig)
    thresholds: ThresholdsConfig = field(default_factory=ThresholdsConfig)
    timeout: TimeoutConfig = field(default_factory=TimeoutConfig)
    stego: StegoConfig = field(default_factory=StegoConfig)


@dataclass
class FilterRule:
    enabled: bool = True
    pattern: str = ""
    description: str = ""


# 老版 prekikoeru（Tkinter 版）config.yaml 的 filter.keyword：顺序、启用状态照搬。
# 被注释掉的两条（“所有没有 SE”“MP3”）也保留，但 enabled=False。
_LEGACY_FILTER_RULES: Tuple[Tuple[bool, str, str], ...] = (
    (
        True,
        r"(?:SE|音|音效)(?:[な無]し|CUT).*\.WAV$|(?:NO|无)(?:SE|音效).*\.WAV$|(?:音声のみ).*\.WAV$",
        "过滤没有 SE 的 WAV 文件（SE/音/音效なし/CUT、NO SE、音声のみ）",
    ),
    (
        True,
        r"WAV.*(?:SE|音|音效)(?:[な無]し|CUT)[^\\]*$|(?:SE|音|音效)(?:[な無]し|CUT)[^\.]WAV[^\\]*$|WAV.*(?:NO|无)(?:SE|音效)[^\\]*$|(?:NO|无)(?:SE|音效)[^\.]*WAV[^\\]*$|WAV.*(?:音声のみ)[^\\]*$|(?:音声のみ)[^\.]WAV[^\\]*$",
        "过滤没有 SE 的文件夹（目录名含 WAV + SEなし/CUT、音声のみ 等）",
    ),
    (True, "効果音カット", "过滤文件名含「効果音カット」的条目"),
    (
        False,
        r"(?:SE|音)(?:[な無]し|CUT)|NOSE",
        "过滤所有没有 SE 的文件和文件夹（旧版里被注释，默认不启用）",
    ),
    (False, "MP3", "过滤 MP3 文件（旧版里被注释，默认不启用）"),
    (True, "FULL", "过滤不分轨的完整长音频（文件名含 FULL）"),
    (True, "反転", "过滤左右音轨反转的条目（文件名含 反転）"),
)

_LEGACY_FILTER_DESCRIPTIONS = {
    pattern: description for _, pattern, description in _LEGACY_FILTER_RULES
}

# macOS 打包附带的元数据：DLsite 上不少包是在 Mac 上压的，里面会带 __MACOSX/._* 这类
# AppleDouble 元数据（几十到几百字节）和 .DS_Store。它们不是音频内容，
# 解出来只会让输出目录多一棵“结构一样但文件是空的”子树。默认启用。
_DEFAULT_JUNK_FILTER_RULES: Tuple[Tuple[bool, str, str], ...] = (
    (
        True,
        r"(^|[\\/])__MACOSX([\\/]|$)",
        "过滤 macOS 打包附带的 __MACOSX 元数据目录",
    ),
    (
        True,
        r"(^|[\\/])\.(DS_Store|_)",
        "过滤 macOS 的 .DS_Store 与 AppleDouble ._* 文件",
    ),
)


def _default_filter_rules() -> List[FilterRule]:
    """默认过滤规则 = 老版 keyword + macOS 元数据；每次新建对象，避免 pre/post 共享。"""
    return [
        FilterRule(enabled=enabled, pattern=pattern, description=description)
        for enabled, pattern, description in (
            *_LEGACY_FILTER_RULES,
            *_DEFAULT_JUNK_FILTER_RULES,
        )
    ]


def _legacy_description(pattern: str) -> str:
    """旧版配置只有正则字符串，这里补上可读说明；不认识的标成旧版自定义。"""
    return _LEGACY_FILTER_DESCRIPTIONS.get(pattern.strip(), "旧版自定义规则")


@dataclass
class FiltersConfig:
    filter_dirs: bool = True
    match: str = "relative"  # relative | name
    pre: List[FilterRule] = field(default_factory=_default_filter_rules)
    post: List[FilterRule] = field(default_factory=_default_filter_rules)


@dataclass
class MetadataConfig:
    locale: str = "zh_cn"
    proxy: str = "system"
    connect_timeout: float = 10.0
    read_timeout: float = 10.0
    sleep_interval: float = 1.0
    retry: int = 3
    cache_ttl_days: int = 30


@dataclass
class RenamingConfig:
    template: str = "[{rjcode}][{maker_name}] {work_name} {cv_list}"
    date_format: str = "%y%m%d"
    delimiter: str = " "
    cv_left: str = "(CV "
    cv_right: str = ")"
    exclude_bracketed: bool = True
    fullwidth_illegal: bool = False
    make_icon: bool = True
    remove_jpg: bool = True
    tags_max: int = 5
    tags_order: List[Any] = field(default_factory=list)
    title_language_order: List[str] = field(default_factory=lambda: ["ja_jp", "zh_cn", "zh_tw"])
    rjcode_language_order: List[str] = field(default_factory=lambda: ["ja_jp"])
    scan_depth: int = 2
    # 内层包 RJ 和父作品不同（另一个作品）时：True=单独改名成子目录，False=拍平合并
    separate_foreign_inner: bool = False


@dataclass
class UiConfig:
    theme: str = "system"
    log_level: str = "info"
    auto_next: bool = True


@dataclass
class AppConfig:
    version: int = CONFIG_VERSION
    paths: PathsConfig = field(default_factory=PathsConfig)
    deletion: DeletionConfig = field(default_factory=DeletionConfig)
    extraction: ExtractionConfig = field(default_factory=ExtractionConfig)
    filters: FiltersConfig = field(default_factory=FiltersConfig)
    blacklist: List[str] = field(default_factory=lambda: ["epub", "pptx"])
    metadata: MetadataConfig = field(default_factory=MetadataConfig)
    renaming: RenamingConfig = field(default_factory=RenamingConfig)
    ui: UiConfig = field(default_factory=UiConfig)


@dataclass
class LoadedConfig:
    config: AppConfig
    warnings: List[str] = field(default_factory=list)
    migrated: bool = False
    created: bool = False


_NEW_TOP_LEVEL = {
    "version",
    "paths",
    "deletion",
    "extraction",
    "filters",
    "blacklist",
    "metadata",
    "renaming",
    "ui",
}
_OLD_TOP_LEVEL = {
    "path",
    "logical_deletion",
    "del_after_unzip",
    "del_after_reunzip",
    "filter",
    "auto_next",
    "max_thread",
    "thread_threshold_mb",
    "thread_compression_ratio",
    "scaner_max_depth",
    "scraper_locale",
    "scraper_connect_timeout",
    "scraper_read_timeout",
    "scraper_sleep_interval",
    "scraper_http_proxy",
    "renamer_template",
    "renamer_release_date_format",
    "renamer_delimeter",
    "renamer_delimiter",
    "renamer_exclude_square_brackets_in_work_name_flag",
    "renamer_illegal_character_to_full_width_flag",
    "make_folder_icon",
    "remove_jpg_file",
    "renamer_tags_max_number",
    "renamer_tags_ordered_list",
    "renamer_title_language_order",
    "renamer_rjcode_language_order",
    "cv_list_left",
    "cv_list_right",
}


def default_config() -> AppConfig:
    return AppConfig()


def migrate_template(template: str) -> str:
    """把旧版 `[rjcode][maker_name] work_name` 迁移成 `[{rjcode}]...`。"""
    result = template
    for old, new in _OLD_TEMPLATE_TOKENS.items():
        result = re.sub(
            rf"(?<![\{{\w]){re.escape(old)}(?![\}}\w])",
            "{" + new + "}",
            result,
        )
    return result


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _first(raw: Dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in raw and raw[key] is not None:
            return raw[key]
    return None


def _rules(value: Any) -> List[FilterRule]:
    if not isinstance(value, list):
        return []
    rules = []
    for item in value:
        if isinstance(item, str):
            rules.append(FilterRule(pattern=item, description=_legacy_description(item)))
        elif isinstance(item, dict):
            rules.append(
                FilterRule(
                    enabled=bool(item.get("enabled", True)),
                    pattern=str(item.get("pattern", "")),
                    description=str(item.get("description", "")),
                )
            )
    return rules


def _legacy_rules_from_keywords(value: Any) -> List[FilterRule]:
    """旧版 `filter.keyword` → 规则；被注释掉（YAML 里不存在）的已知规则补成禁用。"""
    rules = _rules(value)
    seen = {rule.pattern for rule in rules}
    for enabled, pattern, description in _LEGACY_FILTER_RULES:
        if pattern not in seen:
            rules.append(
                FilterRule(enabled=False, pattern=pattern, description=description or "旧版注释规则")
            )
    return rules


def config_from_mapping(raw: Dict[str, Any]) -> LoadedConfig:
    if not isinstance(raw, dict):
        raise ConfigError("配置根节点必须是映射")

    warnings: List[str] = []
    base = asdict(default_config())
    migrated = False

    # 先合并新格式的分节
    for section in ("paths", "deletion", "extraction", "filters", "metadata", "renaming", "ui"):
        incoming = raw.get(section)
        if isinstance(incoming, dict):
            for key, value in incoming.items():
                if key in base[section]:
                    base[section][key] = value
                else:
                    warnings.append(f"未知配置项 {section}.{key}，已忽略")

    # 旧 V2.1 预览配置的字段名/类型兼容：io_shared -> io_parallel，mmt_* -> 字符串
    extraction_section = base.get("extraction")
    if isinstance(extraction_section, dict):
        classification_raw = extraction_section.get("classification")
        if isinstance(classification_raw, dict):
            if "io_shared" in classification_raw and "io_parallel" not in classification_raw:
                classification_raw["io_parallel"] = classification_raw.pop("io_shared")
                warnings.append(
                    "extraction.classification.io_shared 已改名为 io_parallel，已自动迁移"
                )
                migrated = True
            for key in ("mmt_mt", "mmt_st"):
                value = classification_raw.get(key)
                if value is not None and not isinstance(value, str):
                    classification_raw[key] = str(value)

    # 旧格式迁移
    old_path = _as_dict(raw.get("path"))
    if "output" in old_path and not _as_dict(raw.get("paths")).get("output"):
        base["paths"]["output"] = old_path["output"]
        migrated = True
    if "recycle" in old_path and not _as_dict(raw.get("paths")).get("recycle"):
        base["paths"]["recycle"] = old_path["recycle"]
        migrated = True

    if "logical_deletion" in raw and "deletion" not in raw:
        base["deletion"]["mode"] = "recycle" if raw["logical_deletion"] else "permanent"
        migrated = True
    if "del_after_unzip" in raw and "deletion" not in raw:
        base["deletion"]["after_extract"] = bool(raw["del_after_unzip"])
        migrated = True
    if "del_after_reunzip" in raw and "deletion" not in raw:
        base["deletion"]["after_inner"] = bool(raw["del_after_reunzip"])
        migrated = True

    old_filter = _as_dict(raw.get("filter"))
    if "filters" not in raw:
        if "filte_dir" in old_filter:
            base["filters"]["filter_dirs"] = bool(old_filter["filte_dir"])
            migrated = True
        if "keyword" in old_filter:
            # 旧版一个列表同时用于前后置；迁移到两套规则
            legacy_rules = [asdict(r) for r in _legacy_rules_from_keywords(old_filter["keyword"])]
            base["filters"]["pre"] = list(legacy_rules)
            base["filters"]["post"] = list(legacy_rules)
            migrated = True

    if "blacklist" in raw:
        base["blacklist"] = list(raw["blacklist"] or [])

    if "auto_next" in raw and "ui" not in raw:
        base["ui"]["auto_next"] = bool(raw["auto_next"])
        migrated = True
    if "max_thread" in raw and "extraction" not in raw:
        base["extraction"]["max_parallel"] = int(raw["max_thread"])
        migrated = True
    if "thread_threshold_mb" in raw and "extraction" not in raw:
        base["extraction"]["thresholds"]["avg_file_mb"] = float(raw["thread_threshold_mb"])
        migrated = True
    if "thread_compression_ratio" in raw and "extraction" not in raw:
        base["extraction"]["thresholds"]["compression_ratio"] = float(raw["thread_compression_ratio"])
        migrated = True

    # V2.1（2026-11-23）：旧的“平均大小 + 压缩率 + 强制并行”三阈值换成
    # “条目数 ≥ 4 且平均条目 ≥ 4MB”。只迁移“仍是旧默认值”的配置，避免覆盖手动调过的值。
    if raw.get("version", 0) < 3:
        thresholds_raw = _as_dict(base["extraction"].get("thresholds"))
        try:
            threshold_values = (
                float(thresholds_raw.get("avg_file_mb", 4.0)),
                float(thresholds_raw.get("compression_ratio", 50.0)),
                float(thresholds_raw.get("force_parallel_mb", 200.0)),
            )
        except (TypeError, ValueError):
            threshold_values = None
        old_defaults = (25.6, 50.0, 200.0)
        if threshold_values is not None and all(
            abs(actual - expected) < 1e-6
            for actual, expected in zip(threshold_values, old_defaults)
        ):
            thresholds_raw["avg_file_mb"] = 4.0
            warnings.append(
                "旧默认并行阈值（平均 25.6MB / 压缩率 50% / 强制 200MB）已更新为"
                "「条目数 ≥ 4 且平均 ≥ 4MB」；压缩率和强制并行字段不再参与决策"
            )
            migrated = True

    if "scraper_locale" in raw and "metadata" not in raw:
        base["metadata"]["locale"] = raw["scraper_locale"]
        migrated = True
    if "scraper_connect_timeout" in raw and "metadata" not in raw:
        base["metadata"]["connect_timeout"] = float(raw["scraper_connect_timeout"])
        migrated = True
    if "scraper_read_timeout" in raw and "metadata" not in raw:
        base["metadata"]["read_timeout"] = float(raw["scraper_read_timeout"])
        migrated = True
    if "scraper_sleep_interval" in raw and "metadata" not in raw:
        base["metadata"]["sleep_interval"] = float(raw["scraper_sleep_interval"])
        migrated = True
    if "scraper_http_proxy" in raw and "metadata" not in raw:
        proxy = raw["scraper_http_proxy"]
        base["metadata"]["proxy"] = proxy if proxy else "system"
        migrated = True
    if "scaner_max_depth" in raw and "renaming" not in raw:
        base["renaming"]["scan_depth"] = int(raw["scaner_max_depth"])
        migrated = True

    renaming_map = {
        "renamer_template": ("template", migrate_template),
        "renamer_release_date_format": ("date_format", str),
        "renamer_delimiter": ("delimiter", str),
        "renamer_delimeter": ("delimiter", str),
        "renamer_exclude_square_brackets_in_work_name_flag": ("exclude_bracketed", bool),
        "renamer_illegal_character_to_full_width_flag": ("fullwidth_illegal", bool),
        "make_folder_icon": ("make_icon", bool),
        "remove_jpg_file": ("remove_jpg", bool),
        "renamer_tags_max_number": ("tags_max", int),
        "renamer_tags_ordered_list": ("tags_order", list),
        "renamer_title_language_order": ("title_language_order", list),
        "renamer_rjcode_language_order": ("rjcode_language_order", list),
    }
    for old_key, (new_key, converter) in renaming_map.items():
        if old_key in raw and "renaming" not in raw:
            value = raw[old_key]
            base["renaming"][new_key] = converter(value) if converter is not migrate_template else converter(value)
            migrated = True
    for key in ("cv_list_left", "cv_list_right"):
        if key in raw and "renaming" not in raw:
            base["renaming"][key.replace("cv_list_", "cv_")] = raw[key]
            migrated = True

    unknown = set(raw) - _NEW_TOP_LEVEL - _OLD_TOP_LEVEL
    for key in sorted(unknown):
        warnings.append(f"未知配置项 {key}，已忽略")

    # 新格式里的规则列表需要把 dict 转 FilterRule
    base["filters"]["pre"] = [asdict(r) for r in _rules(base["filters"].get("pre"))]
    base["filters"]["post"] = [asdict(r) for r in _rules(base["filters"].get("post"))]

    # 旧配置没有 version，新配置 version=2
    version = raw.get("version", 0)
    migrated = migrated or version != CONFIG_VERSION

    config = _construct(base)
    if _upgrade_legacy_filters(config.filters):
        migrated = True
    return LoadedConfig(config=config, warnings=warnings, migrated=migrated)


def _upgrade_legacy_filters(filters: FiltersConfig) -> bool:
    """旧 v2 配置里 `description: legacy` 的规则补中文说明，并补回老版被注释的禁用规则。

    只处理带 `legacy` 标记的配置——那是旧版导入时留下的记号；用户自己写的空说明不动。
    """
    groups = (filters.pre, filters.post)
    if not any(rule.description == "legacy" for group in groups for rule in group):
        return False
    for group in groups:
        for rule in group:
            if rule.description == "legacy":
                rule.description = _legacy_description(rule.pattern)
        seen = {rule.pattern for rule in group}
        for _, pattern, description in _LEGACY_FILTER_RULES:
            if pattern not in seen:
                group.append(
                    FilterRule(enabled=False, pattern=pattern, description=description)
                )
    return True


def _construct(base: Dict[str, Any]) -> AppConfig:
    try:
        extraction_raw = dict(base["extraction"])
        thresholds = ThresholdsConfig(**_as_dict(extraction_raw.pop("thresholds", {})))
        timeout = TimeoutConfig(**_as_dict(extraction_raw.pop("timeout", {})))
        stego = StegoConfig(**_as_dict(extraction_raw.pop("stego", {})))
        classification_raw = extraction_raw.pop("classification", {})
        if isinstance(classification_raw, ClassificationConfig):
            classification = classification_raw
        else:
            classification = ClassificationConfig(**_as_dict(classification_raw))
        extraction = ExtractionConfig(
            thresholds=thresholds,
            timeout=timeout,
            stego=stego,
            classification=classification,
            **extraction_raw,
        )
        filters_raw = dict(base["filters"])
        filters = FiltersConfig(
            filter_dirs=bool(filters_raw.get("filter_dirs", True)),
            match=str(filters_raw.get("match", "relative")),
            pre=[_rule_from_dict(r) for r in filters_raw.get("pre", [])],
            post=[_rule_from_dict(r) for r in filters_raw.get("post", [])],
        )
        renaming_raw = dict(base["renaming"])
        renaming = RenamingConfig(**renaming_raw)
        return AppConfig(
            version=CONFIG_VERSION,
            paths=PathsConfig(**_as_dict(base["paths"])),
            deletion=DeletionConfig(**_as_dict(base["deletion"])),
            extraction=extraction,
            filters=filters,
            blacklist=list(base.get("blacklist") or []),
            metadata=MetadataConfig(**_as_dict(base["metadata"])),
            renaming=renaming,
            ui=UiConfig(**_as_dict(base["ui"])),
        )
    except (TypeError, ValueError) as err:
        raise ConfigError(f"配置结构无效：{err}") from err


def _rule_from_dict(item: Any) -> FilterRule:
    if isinstance(item, FilterRule):
        return item
    if isinstance(item, dict):
        return FilterRule(
            enabled=bool(item.get("enabled", True)),
            pattern=str(item.get("pattern", "")),
            description=str(item.get("description", "")),
        )
    if isinstance(item, str):
        return FilterRule(pattern=item, description=_legacy_description(item))
    raise ConfigError(f"过滤规则格式无效：{item!r}")


def validate_config(config: AppConfig) -> List[str]:
    errors: List[str] = []
    if not config.paths.output:
        errors.append("paths.output 不能为空")
    if config.deletion.mode not in {"recycle", "permanent", "keep"}:
        errors.append("deletion.mode 必须是 recycle/permanent/keep")
    if config.deletion.mode == "recycle" and not config.paths.recycle:
        errors.append("deletion.mode=recycle 时 paths.recycle 不能为空")
    if config.extraction.max_parallel < 1:
        errors.append("extraction.max_parallel 必须 >= 1")
    if not 1 <= config.extraction.task_workers <= 8:
        errors.append("extraction.task_workers 必须在 1–8 之间")
    if not 1 <= config.extraction.global_7z_limit <= 16:
        errors.append("extraction.global_7z_limit 必须在 1–16 之间")
    if (
        config.extraction.task_workers > 1
        and config.extraction.global_7z_limit < config.extraction.task_workers
    ):
        errors.append(
            "extraction.global_7z_limit 不能小于 task_workers（否则 worker 会互相等许可）"
        )
    classification = config.extraction.classification
    if not 1 <= classification.st_parallel <= 6:
        errors.append("extraction.classification.st_parallel 必须在 1–6 之间")
    if not 1 <= classification.io_parallel <= 6:
        errors.append("extraction.classification.io_parallel 必须在 1–6 之间")
    for field_name, value in (
        ("mmt_mt", classification.mmt_mt),
        ("mmt_st", classification.mmt_st),
    ):
        text = str(value if value is not None else "default").strip()
        if text != "default":
            try:
                mmt_value = int(text)
            except ValueError:
                errors.append(
                    f'extraction.classification.{field_name} 必须是 "default" 或 1–16'
                )
            else:
                if not 1 <= mmt_value <= 16:
                    errors.append(
                        f"extraction.classification.{field_name} 必须在 1–16 之间"
                    )
    if config.extraction.strategy not in {"auto", "single", "parallel"}:
        errors.append("extraction.strategy 必须是 auto/single/parallel")
    if config.extraction.encoding not in {"auto", "utf-8", "shift_jis"}:
        errors.append("extraction.encoding 必须是 auto/utf-8/shift_jis")
    if config.extraction.thresholds.avg_file_mb < 0:
        errors.append("extraction.thresholds.avg_file_mb 不能为负")
    if config.extraction.thresholds.avg_file_mb > 1_000_000:
        errors.append("extraction.thresholds.avg_file_mb 不能超过 1000000")
    for group_name, rules in (("pre", config.filters.pre), ("post", config.filters.post)):
        for index, rule in enumerate(rules, 1):
            if not rule.pattern:
                errors.append(f"filters.{group_name}[{index}] 正则为空")
                continue
            try:
                re.compile(rule.pattern, re.IGNORECASE)
            except re.error as err:
                errors.append(f"filters.{group_name}[{index}] 正则无效：{err}")

    template = config.renaming.template or ""
    if not template:
        errors.append("renaming.template 不能为空")
    else:
        try:
            fields = [name for _, name, _, _ in Formatter().parse(template) if name]
        except ValueError as err:
            errors.append(f"renaming.template 格式无效：{err}")
            fields = []
        unknown = [name for name in fields if name not in _TEMPLATE_FIELDS]
        if unknown:
            errors.append(f"renaming.template 含未知变量：{', '.join(unknown)}")
        if "rjcode" not in fields:
            errors.append("renaming.template 必须包含 {rjcode}")
    for field_name, order in (
        ("title_language_order", config.renaming.title_language_order),
        ("rjcode_language_order", config.renaming.rjcode_language_order),
    ):
        for lang in order:
            if lang not in {"ja_jp", "zh_cn", "zh_tw"}:
                errors.append(f"renaming.{field_name} 含不支持的语言：{lang}")
    for item in config.renaming.tags_order:
        if isinstance(item, list) and len(item) != 2:
            errors.append("renaming.tags_order 的列表项必须是 [原标签, 替换名]")
    return errors


def resolve_paths(config: AppConfig, base: Optional[Path] = None) -> None:
    """把 output/recycle/temp 相对路径解析成绝对路径（就地修改）。"""
    base = Path(base) if base is not None else Path.cwd()
    for name in ("output", "recycle", "temp"):
        raw = getattr(config.paths, name)
        if not raw:
            continue
        path = Path(str(raw)).expanduser()
        if not path.is_absolute():
            path = base / path
        setattr(config.paths, name, str(path.resolve()))


def load_config(path: Path) -> LoadedConfig:
    if yaml is None:
        raise ConfigError("缺少 PyYAML，无法读取配置")
    path = Path(path)
    if not path.exists():
        config = default_config()
        save_config(config, path)
        return LoadedConfig(
            config=config,
            warnings=["配置文件不存在，已生成默认配置"],
            created=True,
        )
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as err:
        raise ConfigError(f"配置文件解析失败：{err}") from err
    if not isinstance(raw, dict):
        raise ConfigError("配置根节点必须是映射")
    return config_from_mapping(raw)


def save_config(config: AppConfig, path: Path) -> None:
    if yaml is None:
        raise ConfigError("缺少 PyYAML，无法保存配置")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    data = asdict(config)
    with open(tmp, "w", encoding="utf-8") as file:
        yaml.safe_dump(data, file, allow_unicode=True, sort_keys=False)
    os.replace(tmp, path)
