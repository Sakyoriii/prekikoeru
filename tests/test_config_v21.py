from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.core.config import (  # noqa: E402
    ClassificationConfig,
    config_from_mapping,
    default_config,
    load_config,
    save_config,
    validate_config,
)


class V21DefaultsTest(unittest.TestCase):
    def test_extraction_defaults(self):
        config = default_config()
        self.assertEqual(config.extraction.task_workers, 2)
        self.assertEqual(config.extraction.global_7z_limit, 6)
        classification = config.extraction.classification
        self.assertEqual(classification, ClassificationConfig())
        self.assertTrue(classification.enabled)
        self.assertTrue(classification.mt_exclusive)
        self.assertEqual(classification.st_parallel, 6)
        self.assertEqual(classification.io_parallel, 6)
        self.assertEqual(classification.mmt_mt, "default")
        self.assertEqual(classification.mmt_st, "default")

    def test_defaults_are_valid(self):
        self.assertEqual(validate_config(default_config()), [])


class V21MappingTest(unittest.TestCase):
    def test_nested_classification_override(self):
        loaded = config_from_mapping(
            {
                "extraction": {
                    "task_workers": 3,
                    "global_7z_limit": 8,
                    "classification": {
                        "enabled": False,
                        "mt_exclusive": False,
                        "st_parallel": 2,
                        "io_parallel": 1,
                        "mmt_mt": "4",
                        "mmt_st": 2,
                    },
                }
            }
        )
        classification = loaded.config.extraction.classification
        self.assertEqual(loaded.config.extraction.task_workers, 3)
        self.assertEqual(loaded.config.extraction.global_7z_limit, 8)
        self.assertFalse(classification.enabled)
        self.assertFalse(classification.mt_exclusive)
        self.assertEqual(classification.st_parallel, 2)
        self.assertEqual(classification.io_parallel, 1)
        self.assertEqual(classification.mmt_mt, "4")
        self.assertEqual(classification.mmt_st, "2")
        self.assertEqual(validate_config(loaded.config), [])

    def test_legacy_io_shared_field_is_migrated(self):
        loaded = config_from_mapping(
            {
                "extraction": {
                    "classification": {
                        "io_shared": 2,
                        "mmt_st": 1,
                    }
                }
            }
        )
        classification = loaded.config.extraction.classification
        self.assertEqual(classification.io_parallel, 2)
        self.assertEqual(classification.mmt_st, "1")
        self.assertTrue(any("io_shared" in item for item in loaded.warnings))

    def test_roundtrip_yaml(self):
        config = default_config()
        config.extraction.task_workers = 4
        config.extraction.global_7z_limit = 8
        config.extraction.classification.st_parallel = 2
        config.extraction.classification.io_parallel = 1
        config.extraction.classification.mmt_st = "1"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            save_config(config, path)
            loaded = load_config(path)
        self.assertEqual(loaded.config.extraction.task_workers, 4)
        self.assertEqual(loaded.config.extraction.global_7z_limit, 8)
        self.assertEqual(loaded.config.extraction.classification.st_parallel, 2)
        self.assertEqual(loaded.config.extraction.classification.io_parallel, 1)
        self.assertEqual(loaded.config.extraction.classification.mmt_st, "1")


class V21ValidationTest(unittest.TestCase):
    def test_worker_and_limit_bounds(self):
        config = default_config()
        config.extraction.task_workers = 0
        self.assertTrue(any("task_workers" in item for item in validate_config(config)))

        config = default_config()
        config.extraction.global_7z_limit = 17
        self.assertTrue(any("global_7z_limit" in item for item in validate_config(config)))

    def test_limit_must_cover_workers(self):
        config = default_config()
        config.extraction.task_workers = 4
        config.extraction.global_7z_limit = 3
        errors = validate_config(config)
        self.assertTrue(any("task_workers" in item for item in errors))

    def test_classification_ranges(self):
        for field_name, value in (
            ("st_parallel", 7),
            ("io_parallel", 0),
            ("io_parallel", 7),
            ("mmt_st", "0"),
            ("mmt_st", "17"),
            ("mmt_st", "bogus"),
            ("mmt_mt", "bogus"),
            ("mmt_mt", "0"),
            ("mmt_mt", "17"),
        ):
            config = default_config()
            setattr(config.extraction.classification, field_name, value)
            errors = validate_config(config)
            self.assertTrue(
                any("classification" in item for item in errors),
                msg=f"{field_name}={value!r} 应该报错：{errors}",
            )


if __name__ == "__main__":
    unittest.main()
