from __future__ import annotations

import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.stages.rename import RenameStage  # noqa: E402
from prekikoeru.core.config import RenamingConfig  # noqa: E402
from prekikoeru.core.scan import find_work_folders  # noqa: E402
from prekikoeru.infra.dlsite.errors import MetadataError, MetadataNotFound, RenameError  # noqa: E402
from prekikoeru.infra.dlsite.models import WorkMetadata  # noqa: E402


class FakeMetadata:
    def __init__(self, metadata=None, errors=None):
        self.metadata = metadata or {}
        self.errors = errors or {}
        self.calls = []

    def resolve(self, rjcode, *, title_order=(), rjcode_order=()):
        self.calls.append((rjcode, tuple(title_order), tuple(rjcode_order)))
        if rjcode in self.errors:
            raise self.errors[rjcode]
        return self.metadata.get(
            rjcode,
            WorkMetadata(
                rjcode=rjcode,
                work_name=f"作品{rjcode}",
                maker_name="社团",
                release_date="2025-03-04",
                cvs=["CV1"],
            ),
        )


class FindWorkFoldersTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_finds_nested_work_folders_and_stops_at_match(self):
        top = self.root / "合集"
        work = top / "作品 RJ123456"
        nested = work / "内层 RJ999999"
        nested.mkdir(parents=True)

        found = find_work_folders(self.root, max_depth=2)
        self.assertEqual([item.rjcode for item in found], ["RJ123456"])
        self.assertEqual(found[0].path, work)

    def test_depth_limit(self):
        deep = self.root / "a" / "b" / "RJ123456"
        deep.mkdir(parents=True)
        self.assertEqual(find_work_folders(self.root, max_depth=1), [])
        self.assertEqual([item.rjcode for item in find_work_folders(self.root, max_depth=3)], ["RJ123456"])

    def test_root_itself_is_checked(self):
        root = self.root / "RJ123456"
        (root / "RJ999999").mkdir(parents=True)
        found = find_work_folders(root, max_depth=5)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].path, root)

    def test_missing_root_returns_empty(self):
        self.assertEqual(find_work_folders(self.root / "nope"), [])


class RenameStageTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.config = RenamingConfig(
            template="{work_name} [{rjcode}]",
            scan_depth=2,
        )

    def _work(self, name):
        folder = self.root / name
        folder.mkdir(parents=True)
        (folder / "track.wav").write_bytes(b"x")
        return folder

    def test_renames_detected_work_folder(self):
        folder = self._work("乱名 RJ123456")
        stage = RenameStage(FakeMetadata(), self.config)

        outcome = stage.run(self.root)
        self.assertEqual(len(outcome.results), 1)
        result = outcome.results[0]
        self.assertEqual(result.status, "renamed")
        self.assertEqual(result.new_folder.name, "作品RJ123456 [RJ123456]")
        self.assertTrue(result.new_folder.is_dir())
        self.assertFalse(folder.exists())
        self.assertIsNone(outcome.new_root)

    def test_renames_multiple_work_folders(self):
        self._work("RJ111111")
        self._work("RJ222222")
        stage = RenameStage(FakeMetadata(), self.config)
        outcome = stage.run(self.root)
        self.assertEqual(len(outcome.results), 2)
        self.assertEqual(len(outcome.renamed), 2)
        self.assertEqual(outcome.failed, [])

    def test_root_rename_reports_new_root(self):
        root = self.root / "RJ123456"
        root.mkdir()
        (root / "a.txt").write_text("x", encoding="utf-8")
        stage = RenameStage(FakeMetadata(), self.config)
        outcome = stage.run(root)
        self.assertIsNotNone(outcome.new_root)
        self.assertEqual(outcome.new_root.name, "作品RJ123456 [RJ123456]")
        self.assertTrue(outcome.new_root.is_dir())
        self.assertFalse(root.exists())

    def test_metadata_failure_keeps_original_folder(self):
        folder = self._work("RJ123456")
        service = FakeMetadata(errors={"RJ123456": MetadataError("抓取失败")})
        stage = RenameStage(service, self.config)
        outcome = stage.run(self.root)

        result = outcome.results[0]
        self.assertTrue(result.failed)
        self.assertEqual(result.code, "PK-2001")
        self.assertTrue(folder.exists())
        self.assertEqual(outcome.first_failure(), result)

    def test_not_found_uses_no_match_code(self):
        """DLsite 查无此作要单独编码，UI 才能把它当「待补 RJ」而不是失败。"""
        folder = self._work("RJ123456")
        service = FakeMetadata(errors={"RJ123456": MetadataNotFound()})
        stage = RenameStage(service, self.config)
        outcome = stage.run(self.root)

        result = outcome.results[0]
        self.assertTrue(result.failed)
        self.assertEqual(result.code, "PK-2003")
        self.assertTrue(folder.exists())

    def test_template_error_is_rename_failure(self):
        self._work("RJ123456")
        config = RenamingConfig(template="{nope}", scan_depth=2)
        stage = RenameStage(FakeMetadata(), config)
        outcome = stage.run(self.root)
        self.assertTrue(outcome.results[0].failed)
        self.assertEqual(outcome.results[0].code, RenameError.code)

    def test_icon_failure_warns_but_renames(self):
        self._work("RJ123456")

        def bad_icon(folder, rjcode, cover_url):
            raise OSError("cover broken")

        metadata = FakeMetadata(
            {"RJ123456": WorkMetadata(rjcode="RJ123456", work_name="作品", cover_url="https://x/cover.jpg")}
        )
        stage = RenameStage(metadata, self.config, icon_writer=bad_icon)
        outcome = stage.run(self.root)

        result = outcome.results[0]
        self.assertEqual(result.status, "renamed")
        self.assertEqual(len(result.warnings), 1)
        self.assertIn("cover broken", result.warnings[0])
        self.assertTrue(result.new_folder.is_dir())

    def test_icon_writer_skipped_when_disabled(self):
        self._work("RJ123456")
        config = RenamingConfig(template="{work_name}", make_icon=False)
        calls = []
        stage = RenameStage(
            FakeMetadata(),
            config,
            icon_writer=lambda folder, rjcode, url: calls.append(rjcode),
        )
        outcome = stage.run(self.root)
        self.assertEqual(outcome.results[0].status, "renamed")
        self.assertEqual(calls, [])

    def test_cancel_before_start(self):
        self._work("RJ123456")
        cancel = threading.Event()
        cancel.set()
        stage = RenameStage(FakeMetadata(), self.config)
        outcome = stage.run(self.root, cancel=cancel)
        self.assertTrue(outcome.cancelled)
        self.assertEqual(outcome.results, [])

    def test_passes_language_order_to_service(self):
        self._work("RJ123456")
        config = RenamingConfig(
            template="{rjcode}",
            title_language_order=["zh_cn", "ja_jp"],
            rjcode_language_order=["ja_jp"],
        )
        service = FakeMetadata()
        RenameStage(service, config).run(self.root)
        self.assertEqual(service.calls[0][1], ("zh_cn", "ja_jp"))
        self.assertEqual(service.calls[0][2], ("ja_jp",))


if __name__ == "__main__":
    unittest.main()
