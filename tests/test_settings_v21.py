from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.core.config import default_config  # noqa: E402
from prekikoeru.engine.serialize import settings_dict  # noqa: E402
from prekikoeru.engine.settings import SettingsError, apply_settings  # noqa: E402


class SettingsV21Test(unittest.TestCase):
    def test_defaults_are_serialized(self):
        payload = settings_dict(default_config())
        self.assertEqual(payload["taskWorkers"], 2)
        self.assertEqual(payload["globalLimit"], 6)
        self.assertTrue(payload["classification"])
        self.assertTrue(payload["mtExclusive"])
        self.assertEqual(payload["stParallel"], 6)
        self.assertEqual(payload["ioParallel"], 6)
        self.assertEqual(payload["mmtMt"], "default")
        self.assertEqual(payload["mmtSt"], "default")
        self.assertTrue(payload["parallelEncrypted"])
        self.assertEqual(payload["avgFileMb"], 4.0)

    def test_apply_all_new_fields(self):
        config = default_config()
        apply_settings(
            config,
            {
                "taskWorkers": 4,
                "globalLimit": 8,
                "classification": False,
                "mtExclusive": False,
                "stParallel": 2,
                "ioParallel": 1,
                "mmtMt": "4",
                "mmtSt": "2",
            },
        )
        extraction = config.extraction
        self.assertEqual(extraction.task_workers, 4)
        self.assertEqual(extraction.global_7z_limit, 8)
        self.assertFalse(extraction.classification.enabled)
        self.assertFalse(extraction.classification.mt_exclusive)
        self.assertEqual(extraction.classification.st_parallel, 2)
        self.assertEqual(extraction.classification.io_parallel, 1)
        self.assertEqual(extraction.classification.mmt_mt, "4")
        self.assertEqual(extraction.classification.mmt_st, "2")

    def test_legacy_io_shared_alias(self):
        config = default_config()
        apply_settings(config, {"ioShared": 1})
        self.assertEqual(config.extraction.classification.io_parallel, 1)

    def test_parallel_switch_and_encrypted_flag(self):
        config = default_config()
        apply_settings(config, {"parallelEncrypted": False})
        self.assertFalse(config.extraction.parallel_encrypted)
        # 前端总开关：把 avgFileMb 写成哨兵值即恒串行
        apply_settings(config, {"avgFileMb": 1_000_000})
        self.assertEqual(config.extraction.thresholds.avg_file_mb, 1_000_000)
        with self.assertRaises(SettingsError):
            apply_settings(config, {"parallelEncrypted": "yes"})

    def test_invalid_new_fields_rejected(self):
        cases = [
            {"taskWorkers": 0},
            {"taskWorkers": 9},
            {"globalLimit": 0},
            {"globalLimit": 17},
            {"stParallel": 7},
            {"ioParallel": 0},
            {"ioParallel": 7},
            {"mmtMt": "abc"},
            {"mmtMt": "17"},
            {"mmtSt": "abc"},
            {"mmtSt": 0},
            {"mmtSt": 17},
        ]
        for patch in cases:
            config = default_config()
            with self.assertRaises(SettingsError, msg=str(patch)):
                apply_settings(config, patch)
            self.assertEqual(config.extraction.task_workers, 2)
            self.assertEqual(config.extraction.global_7z_limit, 6)

    def test_workers_cannot_exceed_limit(self):
        from prekikoeru.core.config import validate_config

        config = default_config()
        apply_settings(config, {"taskWorkers": 4, "globalLimit": 4})
        self.assertEqual(validate_config(config), [])
        apply_settings(config, {"globalLimit": 3})
        self.assertTrue(any("task_workers" in item for item in validate_config(config)))

    def test_save_settings_does_not_mutate_memory_when_disk_write_fails(self):
        import tempfile
        from types import SimpleNamespace
        from unittest import mock
        from prekikoeru.engine.service import EngineService

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_out = root / "out1"
            new_out = root / "out2"
            old_out.mkdir()
            new_out.mkdir()
            cfg = default_config()
            cfg.paths.output = str(old_out)
            cfg.paths.recycle = str(old_out)
            pipeline = SimpleNamespace(config=cfg, output_root=old_out)
            runtime = SimpleNamespace(
                config=cfg,
                config_path=root / "config.yaml",
                pipeline=pipeline,
                store=SimpleNamespace(list_unfinished=list, list_tasks=list),
                manager=None,
                library=None,
            )
            service = EngineService(runtime)
            with mock.patch(
                "prekikoeru.engine.service.save_config",
                side_effect=OSError("disk full"),
            ):
                with self.assertRaises(OSError):
                    service.save_settings({"output": str(new_out), "parallel": 3})

            self.assertIs(runtime.config, cfg)
            self.assertEqual(runtime.config.extraction.max_parallel, 6)
            self.assertEqual(Path(runtime.config.paths.output), old_out)
            self.assertEqual(pipeline.output_root, old_out)

    def test_save_settings_swaps_snapshot_and_rebinds_stages(self):
        import tempfile
        from types import SimpleNamespace
        from prekikoeru.engine.service import EngineService

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_out = root / "out1"
            new_out = root / "out2"
            old_out.mkdir()
            new_out.mkdir()
            old_cfg = default_config()
            old_cfg.paths.output = str(old_out)
            old_cfg.paths.recycle = str(old_out)
            pipeline = SimpleNamespace(config=old_cfg, output_root=old_out)
            rename_stage = SimpleNamespace(config=old_cfg.renaming, icon_writer=None)
            metadata = SimpleNamespace(
                config=old_cfg.metadata,
                client=SimpleNamespace(close=lambda: None),
                download=lambda url: b"",
            )
            runtime = SimpleNamespace(
                config=old_cfg,
                config_path=root / "config.yaml",
                pipeline=pipeline,
                rename_stage=rename_stage,
                metadata=metadata,
                store=SimpleNamespace(list_unfinished=list, list_tasks=list),
                manager=None,
                library=None,
            )
            service = EngineService(runtime)
            service.save_settings(
                {"output": str(new_out), "parallel": 2, "template": "{rjcode} {work_name}"}
            )
            # 旧代对象保持原值（在途任务安全），新代已重绑到各 stage
            self.assertEqual(old_cfg.extraction.max_parallel, 6)
            self.assertIs(pipeline.config, runtime.config)
            self.assertEqual(pipeline.output_root, new_out)
            self.assertIs(rename_stage.config, runtime.config.renaming)
            self.assertEqual(rename_stage.config.template, "{rjcode} {work_name}")
            self.assertIs(metadata.config, runtime.config.metadata)

    def test_httpx_transport_defers_close_while_request_in_flight(self):
        import threading
        from prekikoeru.infra.dlsite.client import HttpxTransport

        entered = threading.Event()
        proceed = threading.Event()
        closed_count = {"n": 0}

        class FakeResponse:
            status_code = 200
            reason_phrase = "OK"

            @staticmethod
            def json():
                return {"ok": True}

        class FakeClient:
            def __init__(self):
                self.closed = False

            def get(self, url, **kwargs):
                entered.set()
                proceed.wait(timeout=2)
                if self.closed:
                    raise RuntimeError("client closed mid-flight")
                return FakeResponse()

            def close(self):
                self.closed = True
                closed_count["n"] += 1

        class FakeHttpx:
            class TimeoutException(Exception):
                pass

            class HTTPError(Exception):
                pass

        transport = HttpxTransport()
        fake_client = FakeClient()
        transport._client = fake_client
        transport._httpx = FakeHttpx

        result = {}
        errors = []

        def worker():
            try:
                result["data"] = transport.get_json("https://example.test/api")
            except BaseException as err:  # noqa: BLE001
                errors.append(err)

        thread = threading.Thread(target=worker)
        thread.start()
        self.assertTrue(entered.wait(timeout=2))

        # 在途请求尚未返回时调用 close()：不能立即关闭底层连接
        transport.close()
        self.assertFalse(fake_client.closed)

        proceed.set()
        thread.join(timeout=2)
        self.assertEqual(errors, [])
        self.assertEqual(result["data"], {"ok": True})
        self.assertTrue(fake_client.closed)
        self.assertEqual(closed_count["n"], 1)


if __name__ == "__main__":
    unittest.main()
