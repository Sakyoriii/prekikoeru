from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.core.config import (  # noqa: E402
    AppConfig,
    ConfigError,
    default_config,
    load_config,
    migrate_template,
    resolve_paths,
    save_config,
    validate_config,
)


LEGACY_YAML = """\
path:
  output: F:\\out
  recycle: F:\\recycle
logical_deletion: true
del_after_unzip: false
del_after_reunzip: true
auto_next: true
max_thread: 6
thread_threshold_mb: 25.6
thread_compression_ratio: 50
filter:
  filte_dir: true
  keyword:
    - "FULL"
    - "反転"
blacklist:
  - epub
scaner_max_depth: 2
scraper_locale: zh_cn
scraper_connect_timeout: 10
scraper_read_timeout: 10
scraper_sleep_interval: 1
scraper_http_proxy: null
renamer_template: '[rjcode][maker_name] work_name cv_list_str'
renamer_release_date_format: '%y%m%d'
renamer_exclude_square_brackets_in_work_name_flag: true
renamer_illegal_character_to_full_width_flag: false
make_folder_icon: true
remove_jpg_file: true
renamer_delimiter: ' '
cv_list_left: '(CV '
cv_list_right: ')'
renamer_tags_max_number: 5
renamer_tags_ordered_list: []
renamer_title_language_order: [ja_jp, zh_cn]
renamer_rjcode_language_order: [ja_jp]
"""


class TemplateTest(unittest.TestCase):
    def test_migrate_template(self):
        old = "[rjcode][maker_name] work_name cv_list_str"
        self.assertEqual(
            migrate_template(old),
            "[{rjcode}][{maker_name}] {work_name} {cv_list}",
        )

    def test_migrate_template_does_not_double_brace(self):
        self.assertEqual(migrate_template("[{rjcode}] {work_name}"), "[{rjcode}] {work_name}")


class ConfigLoadTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_default_is_valid(self):
        config = default_config()
        self.assertEqual(validate_config(config), [])

    def test_default_filters_come_from_legacy_config(self):
        """默认过滤 = 老版 config.yaml 的 keyword + macOS 元数据规则。"""
        config = default_config()
        rules = config.filters.post
        self.assertEqual(len(rules), 9)
        self.assertEqual(
            [rule.enabled for rule in rules],
            [True, True, True, False, False, True, True, True, True],
        )
        self.assertEqual(rules[0].pattern, (
            r"(?:SE|音|音效)(?:[な無]し|CUT).*\.WAV$|(?:NO|无)(?:SE|音效).*\.WAV$|(?:音声のみ).*\.WAV$"
        ))
        self.assertEqual(rules[5].pattern, "FULL")
        self.assertEqual(rules[6].pattern, "反転")
        self.assertEqual(rules[7].pattern, r"(^|[\\/])__MACOSX([\\/]|$)")
        self.assertEqual(rules[8].pattern, r"(^|[\\/])\.(DS_Store|_)")
        self.assertTrue(rules[7].enabled)
        self.assertTrue(rules[8].enabled)
        self.assertTrue(all(rule.description and rule.description != "legacy" for rule in rules))
        # pre/post 不能共享同一批可变对象
        config.filters.pre[0].enabled = False
        self.assertTrue(config.filters.post[0].enabled)

    def test_missing_file_creates_default(self):
        path = self.dir / "config.yaml"
        loaded = load_config(path)
        self.assertTrue(path.exists())
        self.assertTrue(loaded.created)
        self.assertEqual(loaded.config.paths.output, "output")

    def test_roundtrip(self):
        config = default_config()
        config.paths.output = "F:/out"
        config.paths.recycle = "F:/recycle"
        config.filters.post = []
        config.ui.theme = "dark"
        path = self.dir / "config.yaml"
        save_config(config, path)
        loaded = load_config(path).config
        self.assertEqual(loaded.paths.output, "F:/out")
        self.assertEqual(loaded.ui.theme, "dark")
        self.assertEqual(loaded.version, 3)

    def test_resolve_relative_paths(self):
        config = default_config()
        base = self.dir / "base"
        resolve_paths(config, base)
        self.assertEqual(config.paths.output, str((base / "output").resolve()))
        self.assertEqual(config.paths.recycle, str((base / "recycle").resolve()))

    def test_legacy_migration(self):
        path = self.dir / "legacy.yaml"
        path.write_text(LEGACY_YAML, encoding="utf-8")
        loaded = load_config(path)
        config = loaded.config
        self.assertTrue(loaded.migrated)
        self.assertEqual(config.paths.output, "F:\\out")
        self.assertEqual(config.deletion.mode, "recycle")
        self.assertFalse(config.deletion.after_extract)
        self.assertTrue(config.deletion.after_inner)
        self.assertTrue(config.ui.auto_next)
        self.assertEqual(config.extraction.max_parallel, 6)
        # 旧默认阈值 25.6MB 已按形状规则迁移成 4MB，并给出提示
        self.assertEqual(config.extraction.thresholds.avg_file_mb, 4.0)
        self.assertTrue(any("并行阈值" in warning for warning in loaded.warnings))
        self.assertEqual(len(config.filters.pre), 7)
        self.assertEqual(len(config.filters.post), 7)
        self.assertEqual(config.filters.post[0].pattern, "FULL")
        self.assertEqual(config.filters.post[0].description, "过滤不分轨的完整长音频（文件名含 FULL）")
        self.assertEqual(config.filters.post[1].description, "过滤左右音轨反转的条目（文件名含 反転）")
        enabled = [rule for rule in config.filters.post if rule.enabled]
        self.assertEqual([rule.pattern for rule in enabled], ["FULL", "反転"])
        # 旧版被注释的规则也搬过来了，但保持禁用
        disabled = [rule for rule in config.filters.post if not rule.enabled]
        self.assertEqual(len(disabled), 5)
        self.assertTrue(all(rule.description for rule in disabled))
        self.assertEqual(config.blacklist, ["epub"])
        self.assertEqual(config.metadata.locale, "zh_cn")
        self.assertEqual(config.metadata.proxy, "system")
        self.assertEqual(config.renaming.scan_depth, 2)
        self.assertEqual(
            config.renaming.template,
            "[{rjcode}][{maker_name}] {work_name} {cv_list}",
        )
        self.assertEqual(config.renaming.title_language_order, ["ja_jp", "zh_cn"])

    def test_old_default_thresholds_migrate_to_shape_rule(self):
        path = self.dir / "old-thresholds.yaml"
        path.write_text(
            """\
version: 2
paths:
  output: out
  recycle: recycle
extraction:
  thresholds:
    avg_file_mb: 25.6
    compression_ratio: 50.0
    force_parallel_mb: 200.0
""",
            encoding="utf-8",
        )
        loaded = load_config(path)
        self.assertEqual(loaded.config.extraction.thresholds.avg_file_mb, 4.0)
        self.assertTrue(any("并行阈值" in warning for warning in loaded.warnings))

    def test_custom_threshold_is_not_migrated(self):
        path = self.dir / "custom-thresholds.yaml"
        path.write_text(
            """\
version: 2
paths:
  output: out
  recycle: recycle
extraction:
  thresholds:
    avg_file_mb: 8.0
    compression_ratio: 50.0
    force_parallel_mb: 200.0
""",
            encoding="utf-8",
        )
        loaded = load_config(path)
        self.assertEqual(loaded.config.extraction.thresholds.avg_file_mb, 8.0)
        self.assertFalse(any("并行阈值" in warning for warning in loaded.warnings))

    def test_new_format_precedence(self):
        path = self.dir / "new.yaml"
        path.write_text(
            """\
version: 3
paths:
  output: new_out
  recycle: new_recycle
filters:
  pre:
    - enabled: false
      pattern: "SPAM"
      description: x
  post: []
""",
            encoding="utf-8",
        )
        loaded = load_config(path)
        self.assertEqual(loaded.config.paths.output, "new_out")
        self.assertEqual(len(loaded.config.filters.pre), 1)
        self.assertFalse(loaded.config.filters.pre[0].enabled)
        self.assertEqual(loaded.config.filters.pre[0].pattern, "SPAM")
        self.assertFalse(loaded.migrated)

    def test_legacy_description_upgraded_on_load(self):
        """旧 v2 配置里的 description: legacy 要补成中文说明，并补回被注释的禁用规则。"""
        path = self.dir / "legacy-v2.yaml"
        path.write_text(
            """\
version: 3
paths:
  output: out
  recycle: recycle
filters:
  pre:
    - enabled: true
      pattern: "FULL"
      description: legacy
  post:
    - enabled: true
      pattern: "FULL"
      description: legacy
""",
            encoding="utf-8",
        )
        loaded = load_config(path)
        self.assertTrue(loaded.migrated)
        rules = loaded.config.filters.post
        self.assertEqual(len(rules), 7)
        self.assertEqual(rules[0].description, "过滤不分轨的完整长音频（文件名含 FULL）")
        self.assertNotIn("legacy", {rule.description for rule in rules})
        self.assertEqual(len([rule for rule in rules if not rule.enabled]), 6)

    def test_unknown_key_warning(self):
        path = self.dir / "unknown.yaml"
        path.write_text("version: 3\nmystery: 1\n", encoding="utf-8")
        loaded = load_config(path)
        self.assertTrue(any("mystery" in w for w in loaded.warnings))

    def test_bad_yaml(self):
        path = self.dir / "bad.yaml"
        path.write_text("paths: [unclosed\n", encoding="utf-8")
        with self.assertRaises(ConfigError):
            load_config(path)


class ValidationTest(unittest.TestCase):
    def test_invalid_regex(self):
        config = default_config()
        config.filters.post = [__import__("prekikoeru.core.config", fromlist=["FilterRule"]).FilterRule(pattern="(")]
        errors = validate_config(config)
        self.assertTrue(any("正则无效" in e for e in errors))

    def test_template_unknown_field_and_missing_rjcode(self):
        config = default_config()
        config.renaming.template = "{work_name} {nope}"
        errors = validate_config(config)
        self.assertTrue(any("未知变量" in e for e in errors))
        self.assertTrue(any("{rjcode}" in e for e in errors))

    def test_invalid_deletion_and_parallel(self):
        config = default_config()
        config.deletion.mode = "nonsense"
        config.extraction.max_parallel = 0
        errors = validate_config(config)
        self.assertTrue(any("deletion.mode" in e for e in errors))
        self.assertTrue(any("max_parallel" in e for e in errors))


if __name__ == "__main__":
    unittest.main()
