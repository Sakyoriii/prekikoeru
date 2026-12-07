from __future__ import annotations

import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.pipeline import Pipeline  # noqa: E402
from prekikoeru.app.stages.rename import RenameStage  # noqa: E402
from prekikoeru.core.config import default_config  # noqa: E402
from prekikoeru.core.config import FilterRule, RenamingConfig  # noqa: E402
from prekikoeru.core.models import ArchiveEntry, ArchiveInfo  # noqa: E402
from prekikoeru.core.passwords import PasswordContext, PasswordLibrary, TemporaryPasswordStore  # noqa: E402
from prekikoeru.core.tasks import Stage, Task, TaskError, TaskStatus  # noqa: E402
from prekikoeru.infra.dlsite.errors import MetadataError, MetadataNotFound  # noqa: E402
from prekikoeru.infra.dlsite.models import WorkMetadata  # noqa: E402
from prekikoeru.infra.sevenzip.adapter import ExtractResult, PreparedArchive  # noqa: E402
from prekikoeru.infra.sevenzip.progress import ExtractProgress  # noqa: E402
from prekikoeru.infra.sevenzip.errors import (  # noqa: E402
    PK_VOLUME_INCOMPLETE,
    PasswordRejected,
    SevenZipFailed,
)


class FakeMetadata:
    def __init__(self, metadata=None, error=None):
        self.metadata = metadata
        self.error = error
        self.calls = []

    def resolve(self, rjcode, *, title_order=(), rjcode_order=()):
        self.calls.append(rjcode)
        if self.error is not None:
            raise self.error
        return self.metadata or WorkMetadata(rjcode=rjcode, work_name="作品", maker_name="社团")


class FakeSevenZip:
    def __init__(self, info, *, header_encrypted=False, good="good", missing_volume=False):
        self.info = info
        self.header_encrypted = header_encrypted
        self.good = good
        self.missing_volume = missing_volume
        self.prepare_calls = []
        self.extract_calls = []

    def prepare(self, archive, password=None, **kwargs):
        self.prepare_calls.append(password)
        if self.missing_volume:
            raise SevenZipFailed(PK_VOLUME_INCOMPLETE, "missing volume")
        if self.header_encrypted and password != self.good:
            raise PasswordRejected("PK-1102", "wrong password")
        self.info.path = Path(archive)
        return PreparedArchive(path=Path(archive), info=self.info)

    def list(self, archive, password=None, **kwargs):
        raise SevenZipFailed("PK-1101", "not an archive")

    def extract(self, archive, dest, **kwargs):
        self.extract_calls.append(kwargs)
        if self.header_encrypted and kwargs.get("password") != self.good:
            raise PasswordRejected("PK-1102", "wrong password")
        selected = kwargs.get("entries")
        if selected is None:
            selected = [entry.path for entry in self.info.files]
        callback = kwargs.get("on_progress")
        if callback is not None:
            callback(ExtractProgress(percent=10, current_file="a.bin"))
            callback(ExtractProgress(percent=50, current_file="a.bin"))
            callback(ExtractProgress(percent=100))
        for path in selected:
            target = Path(dest) / path
            target.parent.mkdir(parents=True, exist_ok=True)
            entry = next((e for e in self.info.files if e.path == path), None)
            target.write_bytes(b"x" * (entry.size if entry else 0))
        return ExtractResult(0, Path(dest))


def make_info(*entries, encrypted=False, solid=False):
    normalized = []
    for item in entries:
        path, size = item[0], item[1]
        enc = item[2] if len(item) > 2 else encrypted
        normalized.append(ArchiveEntry(path=path, size=size, encrypted=enc))
    return ArchiveInfo(
        path=Path("a.7z"),
        format="7z",
        solid=solid,
        entries=normalized,
    )


class PipelineTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "out"
        self.root.mkdir()
        self.config = default_config()
        self.config.paths.output = str(self.root)

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, fake, task=None, cancel=None, context=None, *, rename_stage=None, on_child=None):
        pipeline = Pipeline(
            fake,
            self.config,
            password_context=context or PasswordContext(),
            rename_stage=rename_stage,
            on_child=on_child,
        )
        task = task or Task(source=Path("a.7z"))
        pipeline.run(task, cancel or threading.Event())
        return task

    def test_probe_and_extract_unencrypted(self):
        info = make_info(("a.txt", 3), ("b.txt", 4))
        fake = FakeSevenZip(info)
        task = self._run(fake)
        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertEqual(task.stage, Stage.SCAN)
        self.assertEqual(task.output_root.name, "a")
        self.assertTrue((task.output_root / "a.txt").exists())
        self.assertEqual(fake.extract_calls[0]["password"], None)

    def test_header_encrypted_finds_password(self):
        info = make_info(("a.bin", 3, True))
        fake = FakeSevenZip(info, header_encrypted=True)
        context = PasswordContext(temp=TemporaryPasswordStore(["bad", "good"]))
        task = self._run(fake, context=context)
        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertEqual(task.password, "good")
        self.assertEqual(fake.prepare_calls[:3], [None, "bad", "good"])

    def test_header_encrypted_no_password(self):
        info = make_info(("a.bin", 3, True))
        fake = FakeSevenZip(info, header_encrypted=True)
        context = PasswordContext(temp=TemporaryPasswordStore(["bad"]))
        task = self._run(fake, context=context)
        self.assertEqual(task.status, TaskStatus.NEEDS_PASSWORD)
        self.assertEqual(task.error.code, "PK-1102")
        self.assertEqual(fake.extract_calls, [])

    def test_missing_volume_fails(self):
        info = make_info(("a.bin", 3, True))
        fake = FakeSevenZip(info, missing_volume=True)
        task = self._run(fake)
        self.assertEqual(task.status, TaskStatus.FAILED)
        self.assertEqual(task.error.code, PK_VOLUME_INCOMPLETE)

    def test_cancel_marks_cancelled(self):
        info = make_info(("a.bin", 3, True))
        fake = FakeSevenZip(info)
        cancel = threading.Event()
        cancel.set()
        task = self._run(fake, cancel=cancel)
        self.assertEqual(task.status, TaskStatus.CANCELLED)

    def test_unnest_moves_single_child(self):
        info = make_info(("inner/file.txt", 3), encrypted=False)
        fake = FakeSevenZip(info)
        task = self._run(fake)
        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertTrue((task.output_root / "file.txt").exists())
        self.assertFalse((task.output_root / "inner").exists())
        self.assertTrue(any(op["op"] == "unnest" for op in task.operations))

    def test_insert_rj_from_parent_folder(self):
        info = make_info(("file.txt", 3))
        fake = FakeSevenZip(info)
        task = Task(source=Path(self._tmp.name) / "RJ123456" / "work.7z")
        self._run(fake, task=task)
        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertEqual(task.output_root.name, "work-RJ123456")

    def test_filter_moves_to_recycle(self):
        info = make_info(("keep.txt", 3), ("drop.wav", 4))
        fake = FakeSevenZip(info)
        self.config.filters.post = [FilterRule(pattern=r"\.wav$")]
        self.config.paths.recycle = str(Path(self._tmp.name) / "recycle")
        task = self._run(fake)
        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertTrue((task.output_root / "keep.txt").exists())
        self.assertFalse((task.output_root / "drop.wav").exists())
        self.assertTrue((Path(self.config.paths.recycle) / "drop.wav").exists())
        self.assertTrue(any(op["op"] == "filter" for op in task.operations))

    def test_nested_archive_callback(self):
        info = make_info(("inner.zip", 5), ("keep.txt", 3))
        fake = FakeSevenZip(info)
        children = []

        def on_child(parent, path):
            children.append((parent.id, Path(path)))

        pipeline = Pipeline(
            fake,
            self.config,
            password_context=PasswordContext(),
            on_child=on_child,
        )
        task = Task(source=Path("a.7z"))
        pipeline.run(task, threading.Event())
        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertEqual(len(children), 1)
        self.assertEqual(children[0][0], task.id)
        self.assertEqual(children[0][1].name, "inner.zip")
        self.assertTrue(any(op["op"] == "nested" for op in task.operations))

    def _rename_stage(self, metadata=None, *, template="{work_name} [{rjcode}]", error=None, icon_writer=None):
        service = FakeMetadata(metadata, error)
        config = RenamingConfig(template=template, scan_depth=2, make_icon=icon_writer is not None)
        return RenameStage(service, config, icon_writer=icon_writer), service

    def test_extract_progress_maps_into_stage_weight(self):
        info = make_info(("a.bin", 10), ("b.bin", 20))
        fake = FakeSevenZip(info)
        updates = []
        pipeline = Pipeline(
            fake,
            self.config,
            on_update=lambda task: updates.append(task.progress),
        )
        task = Task(source=Path("a.7z"))
        pipeline.run(task, threading.Event())

        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertTrue(any(0.03 < value < 0.76 for value in updates))
        self.assertEqual(max(updates), 1.0)

    def test_unencrypted_archive_does_not_record_library_hit(self):
        info = make_info(("track.wav", 5))
        fake = FakeSevenZip(info)
        library = PasswordLibrary()
        library.add("not-needed")
        context = PasswordContext(library=library)
        pipeline = Pipeline(fake, self.config, password_context=context)
        task = Task(source=Path("plain.7z"))
        pipeline.run(task, threading.Event())
        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertIsNone(task.password)
        self.assertEqual(library.entries[0].hits, 0)

    def test_unknown_extension_probed_and_skipped(self):
        info = make_info(("unknown.bin", 4))
        fake = FakeSevenZip(info)
        children = []
        pipeline = Pipeline(
            fake,
            self.config,
            password_context=PasswordContext(),
            on_child=lambda parent, path: children.append(Path(path)),
        )
        task = Task(source=Path("a.7z"))
        pipeline.run(task, threading.Event())
        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertEqual(children, [])

    def test_merge_child_into_parent_work_folder(self):
        info = make_info(("track.wav", 5))
        fake = FakeSevenZip(info)
        parent = Path(self._tmp.name) / "parent-work"
        parent.mkdir()
        source = parent / "child.7z"
        source.write_bytes(b"x")
        task = Task(source=source, merge_into=parent, name="child.7z")
        pipeline = Pipeline(fake, self.config, password_context=PasswordContext())
        pipeline.run(task, threading.Event())

        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertEqual(task.output_root, parent)
        self.assertTrue((parent / "track.wav").exists())
        self.assertFalse(source.exists())
        self.assertTrue(any(op["op"] == "merge_child" for op in task.operations))

    def test_merge_child_with_other_rj_keeps_separate_folder(self):
        """开启开关：内层包是另一个作品（RJ 不同）时按自己的 RJ 单独成子目录。"""
        info = make_info(("track.wav", 5))
        fake = FakeSevenZip(info)
        parent = Path(self._tmp.name) / "作品 [RJ01723714]"
        parent.mkdir()
        source = parent / "RJ01770583.zip"
        source.write_bytes(b"x")
        metadata = WorkMetadata(rjcode="RJ01770583", work_name="副作品", maker_name="社团")
        stage, _ = self._rename_stage(metadata)
        task = Task(source=source, merge_into=parent, name="RJ01770583.zip")
        pipeline = Pipeline(fake, self.config, rename_stage=stage)
        self.config.renaming.separate_foreign_inner = True

        pipeline.run(task, threading.Event())

        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertEqual(task.output_root.name, "副作品 [RJ01770583]")
        self.assertTrue((task.output_root / "track.wav").exists())
        self.assertTrue((parent / "副作品 [RJ01770583]" / "track.wav").exists())

    def test_merge_child_with_other_rj_flattens_by_default(self):
        """默认拍平：RJ 不同的内层包也合并进父目录。"""
        info = make_info(("track.wav", 5))
        fake = FakeSevenZip(info)
        parent = Path(self._tmp.name) / "作品 [RJ01723714]"
        parent.mkdir()
        source = parent / "RJ01770583.zip"
        source.write_bytes(b"x")
        metadata = WorkMetadata(rjcode="RJ01770583", work_name="副作品", maker_name="社团")
        stage, _ = self._rename_stage(metadata)
        task = Task(source=source, merge_into=parent, name="RJ01770583.zip")
        pipeline = Pipeline(fake, self.config, rename_stage=stage)

        pipeline.run(task, threading.Event())

        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertEqual(task.output_root, parent)
        self.assertTrue((parent / "track.wav").exists())

    def test_merge_child_same_rj_still_flattens(self):
        info = make_info(("track.wav", 5))
        fake = FakeSevenZip(info)
        parent = Path(self._tmp.name) / "作品 [RJ01770583]"
        parent.mkdir()
        source = parent / "RJ01770583.zip"
        source.write_bytes(b"x")
        metadata = WorkMetadata(rjcode="RJ01770583", work_name="同作品", maker_name="社团")
        stage, _ = self._rename_stage(metadata)
        task = Task(source=source, merge_into=parent, name="RJ01770583.zip")
        pipeline = Pipeline(fake, self.config, rename_stage=stage)

        pipeline.run(task, threading.Event())

        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertEqual(task.output_root, parent)
        self.assertTrue((parent / "track.wav").exists())

    def test_rename_after_scan_updates_root_and_children(self):
        info = make_info(("inner.zip", 5), ("track.wav", 3))
        fake = FakeSevenZip(info)
        metadata = WorkMetadata(rjcode="RJ123456", work_name="新作", maker_name="社团")
        stage, service = self._rename_stage(metadata)
        children = []

        task = self._run(
            fake,
            task=Task(source=Path("RJ123456.7z")),
            rename_stage=stage,
            on_child=lambda parent, child: children.append(Path(child)),
        )

        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertEqual(task.stage, Stage.RENAME)
        self.assertEqual(task.output_root.name, "新作 [RJ123456]")
        self.assertTrue((task.output_root / "track.wav").exists())
        self.assertEqual(service.calls, ["RJ123456"])
        self.assertEqual(len(children), 1)
        self.assertEqual(children[0].parent, task.output_root)
        self.assertTrue(children[0].exists())
        self.assertTrue(any(op["op"] == "rename_root" for op in task.operations))

    def test_rename_failure_marks_needs_attention(self):
        info = make_info(("track.wav", 3), ("inner.zip", 5))
        fake = FakeSevenZip(info)
        stage, _ = self._rename_stage(error=MetadataError("网络失败"))
        children = []

        task = self._run(
            fake,
            task=Task(source=Path("RJ123456.7z")),
            rename_stage=stage,
            on_child=lambda parent, child: children.append(Path(child)),
        )

        self.assertEqual(task.status, TaskStatus.NEEDS_ATTENTION)
        self.assertEqual(task.error.code, "PK-2001")
        self.assertEqual(task.output_root.name, "RJ123456")
        self.assertTrue((task.output_root / "track.wav").exists())
        # 父任务失败必须终止链，不能把子包提交出去
        self.assertEqual(children, [])
        self.assertTrue(any(op["op"] == "warning" for op in task.operations))

    def test_no_match_still_submits_children(self):
        """缺 RJ 只是没改名，解压结果成立：子包照常提交，任务标待补 RJ。"""
        info = make_info(("track.wav", 3), ("inner.zip", 5))
        fake = FakeSevenZip(info)
        stage, _ = self._rename_stage(error=MetadataNotFound())
        children = []

        task = self._run(
            fake,
            task=Task(source=Path("RJ123456.7z")),
            rename_stage=stage,
            on_child=lambda parent, child: children.append(Path(child)),
        )

        self.assertEqual(task.status, TaskStatus.NEEDS_ATTENTION)
        self.assertEqual(task.error.code, "PK-2003")
        self.assertEqual(task.output_root.name, "RJ123456")
        self.assertEqual(len(children), 1)
        self.assertFalse(any(op["op"] == "warning" for op in task.operations))

    def test_retry_rename_uses_supplied_rjcode(self):
        metadata = WorkMetadata(rjcode="RJ999999", work_name="补号作品", maker_name="社团")
        stage, service = self._rename_stage(metadata)
        pipeline = Pipeline(FakeSevenZip(make_info(("a.txt", 1))), self.config, rename_stage=stage)

        folder = self.root / "RJ123456"
        folder.mkdir()
        (folder / "a.txt").write_text("x", encoding="utf-8")
        task = Task(source=Path("RJ123456.7z"), output_root=folder)
        task.error = TaskError(
            code="PK-2003", message="没匹配到作品", stage=Stage.RENAME, detail=str(folder)
        )

        error = pipeline.retry_rename(task, "RJ999999")

        self.assertIsNone(error)
        self.assertEqual(service.calls, ["RJ999999"])
        self.assertEqual(task.output_root.name, "补号作品 [RJ999999]")
        self.assertTrue((task.output_root / "a.txt").exists())

    def test_rename_icon_failure_does_not_fail_task(self):
        info = make_info(("track.wav", 3))
        fake = FakeSevenZip(info)
        metadata = WorkMetadata(
            rjcode="RJ123456", work_name="新作", cover_url="https://x/cover.jpg"
        )

        def bad_icon(folder, rjcode, cover_url):
            raise OSError("cover down")

        stage, _ = self._rename_stage(metadata, icon_writer=bad_icon)
        task = self._run(fake, task=Task(source=Path("RJ123456.7z")), rename_stage=stage)

        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertTrue(any(op["op"] == "warning" for op in task.operations))
        self.assertTrue(task.output_root.name.startswith("新作"))

    def test_rename_nested_work_folder_remaps_children(self):
        info = make_info(("RJ123456/inner.zip", 5), ("RJ123456/track.wav", 3), ("other/readme.txt", 2))
        fake = FakeSevenZip(info)
        metadata = WorkMetadata(rjcode="RJ123456", work_name="新作", maker_name="社团")
        stage, _ = self._rename_stage(metadata)
        children = []

        task = self._run(
            fake,
            rename_stage=stage,
            on_child=lambda parent, child: children.append(Path(child)),
        )

        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertEqual(task.output_root.name, "a")
        work_dir = task.output_root / "新作 [RJ123456]"
        self.assertTrue(work_dir.is_dir())
        self.assertEqual(len(children), 1)
        self.assertEqual(children[0], work_dir / "inner.zip")
        self.assertTrue(children[0].exists())

    def test_no_rj_marks_for_supplement(self):
        """目录名里没有 RJ：标待补 RJ，而不是静默 DONE。"""
        info = make_info(("track.wav", 3))
        fake = FakeSevenZip(info)
        stage, service = self._rename_stage()
        task = self._run(fake, rename_stage=stage)
        self.assertEqual(task.status, TaskStatus.NEEDS_ATTENTION)
        self.assertEqual(task.error.code, "PK-2003")
        self.assertEqual(task.output_root.name, "a")
        self.assertEqual(service.calls, [])

    def test_child_archive_rj_renames_container_root(self):
        """origin/RJxxxxx.zip 这类套娃：父目录没 RJ，用内层包文件名里的 RJ 改名。"""
        info = make_info(("RJ01772110.zip", 5))
        fake = FakeSevenZip(info)
        metadata = WorkMetadata(rjcode="RJ01772110", work_name="套娃作品", maker_name="社团")
        stage, service = self._rename_stage(metadata)
        children = []

        task = self._run(
            fake,
            task=Task(source=Path("origin")),
            rename_stage=stage,
            on_child=lambda parent, child: children.append(Path(child)),
        )

        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertEqual(service.calls, ["RJ01772110"])
        self.assertEqual(task.output_root.name, "套娃作品 [RJ01772110]")
        self.assertEqual(len(children), 1)
        self.assertEqual(children[0].parent, task.output_root)
        self.assertTrue(children[0].exists())

    def test_obfuscated_digits_supply_rj(self):
        """RJ 前缀被抹掉时（01738678.7zkkk / .7z.001），用 8 位数字补回 RJ 前缀。"""
        info = make_info(("01738678.7z.001", 5), ("3985.txt", 2))
        fake = FakeSevenZip(info)
        metadata = WorkMetadata(rjcode="RJ01738678", work_name="改名作品", maker_name="社团")
        stage, service = self._rename_stage(metadata)

        task = self._run(
            fake,
            task=Task(source=Path("01738678.7zkkk")),
            rename_stage=stage,
            on_child=lambda parent, child: None,
        )

        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertEqual(service.calls, ["RJ01738678"])
        self.assertEqual(task.output_root.name, "改名作品 [RJ01738678]")

    def test_multi_child_rjs_prefer_root_digits(self):
        """多个内层 RJ 时，外层目录数字对得上的那个优先，避免误弹补号。"""
        info = make_info(("RJ01723714.zip", 5), ("RJ01770583.zip", 6))
        fake = FakeSevenZip(info)
        metadata = WorkMetadata(rjcode="RJ01723714", work_name="主作品", maker_name="社团")
        stage, service = self._rename_stage(metadata)

        task = self._run(
            fake,
            task=Task(source=Path("01723714.7zkkk")),
            rename_stage=stage,
            on_child=lambda parent, child: None,
        )

        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertEqual(service.calls, ["RJ01723714"])
        self.assertEqual(task.output_root.name, "主作品 [RJ01723714]")

    def test_multiple_child_rjs_become_candidates(self):
        """包内多个 RJ：不猜，落待补并把候选带出来给前端选。"""
        info = make_info(("RJ111111.zip", 5), ("RJ222222.zip", 6))
        fake = FakeSevenZip(info)
        stage, service = self._rename_stage()
        task = self._run(
            fake,
            task=Task(source=Path("origin")),
            rename_stage=stage,
            on_child=lambda parent, child: None,
        )

        self.assertEqual(task.status, TaskStatus.NEEDS_ATTENTION)
        self.assertEqual(task.error.code, "PK-2003")
        self.assertEqual(task.rj_candidates, ["RJ111111", "RJ222222"])
        self.assertIn("多个 RJ", task.error.message)
        self.assertEqual(service.calls, [])

    def test_multiple_child_rjs_still_candidates_when_separate_enabled(self):
        """开启「异 RJ 单独建子目录」也不影响父作品的候选补号流程。"""
        info = make_info(("RJ111111.zip", 5), ("RJ222222.zip", 6))
        fake = FakeSevenZip(info)
        stage, service = self._rename_stage()
        self.config.renaming.separate_foreign_inner = True
        task = self._run(
            fake,
            task=Task(source=Path("origin")),
            rename_stage=stage,
            on_child=lambda parent, child: None,
        )

        self.assertEqual(task.status, TaskStatus.NEEDS_ATTENTION)
        self.assertEqual(task.rj_candidates, ["RJ111111", "RJ222222"])
        self.assertEqual(service.calls, [])

    def test_retry_rename_renames_root_without_rj(self):
        metadata = WorkMetadata(rjcode="RJ01741442", work_name="补号作品", maker_name="社团")
        stage, service = self._rename_stage(metadata)
        pipeline = Pipeline(FakeSevenZip(make_info(("a.txt", 1))), self.config, rename_stage=stage)

        folder = self.root / "origin"
        folder.mkdir()
        (folder / "a.txt").write_text("x", encoding="utf-8")
        task = Task(source=Path("origin"), output_root=folder)
        task.error = TaskError(
            code="PK-2003",
            message="目录名里没有可识别的 RJ",
            stage=Stage.RENAME,
            detail=str(folder),
        )

        error = pipeline.retry_rename(task, "RJ01741442")

        self.assertIsNone(error)
        self.assertEqual(service.calls, ["RJ01741442"])
        self.assertEqual(task.output_root.name, "补号作品 [RJ01741442]")
        self.assertTrue((task.output_root / "a.txt").exists())

    def test_progress_zero_does_not_throttle_following_heartbeat_percent(self):
        from prekikoeru.infra.sevenzip.progress import ExtractProgress

        pipeline = Pipeline(FakeSevenZip(make_info(("a.bin", 100))), self.config)
        seen = []
        pipeline.on_update = lambda t: seen.append(round(t.progress * 100, 1))
        task = Task(source=Path("a.zip"), progress=0.03)
        cb = pipeline._extract_progress_callback(task)

        # 7z 刚启动吐 0% 不应刷新节流计时器；紧接着到来的心跳 40% 必须立刻生效
        cb(ExtractProgress(percent=0, current_file="a.bin"))
        cb(ExtractProgress(percent=40, current_file=None, speed_bps=1024 * 1024))

        self.assertEqual(seen, [32.2])
        self.assertEqual(task.current_file, "a.bin")
        self.assertEqual(task.speed_bps, 1024 * 1024)

    def test_probe_password_attempts_and_gate_wait_emit_status_milestones(self):
        import time
        from prekikoeru.app.scheduling import ExtractionGate

        info = make_info(("a.bin", 10, True))
        fake = FakeSevenZip(info, header_encrypted=True)
        gate = ExtractionGate(st_limit=2, io_limit=2)
        milestones = []

        pipeline = Pipeline(
            fake,
            self.config,
            password_context=PasswordContext(temp=TemporaryPasswordStore(["bad", "good"])),
            on_milestone=lambda t: milestones.append(
                (t.status, t.stage, t.current_file, round(t.progress, 3))
            ),
            gate=gate,
        )
        task = Task(source=Path("enc.7z"))

        def hold_mt():
            with gate.hold("mt"):
                time.sleep(0.15)

        blocker = threading.Thread(target=hold_mt)
        blocker.start()
        time.sleep(0.02)
        pipeline.run(task, threading.Event())
        blocker.join()

        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertTrue(
            any(stage == Stage.PROBE and cur and cur.startswith("试密码 ") for _, stage, cur, _ in milestones)
        )
        self.assertTrue(
            any(status == TaskStatus.EXTRACTING and stage == Stage.EXTRACT and pct == 0.03 for status, stage, _, pct in milestones)
        )
        self.assertTrue(
            any(cur == "等待并发槽" for _, _, cur, _ in milestones)
        )
        # _probe 已命中的密码应优先交给 ExtractStage，不再把 bad 重新试一遍
        self.assertEqual(fake.extract_calls[0]["password"], "good")


if __name__ == "__main__":
    unittest.main()
