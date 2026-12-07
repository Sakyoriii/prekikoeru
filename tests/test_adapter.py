from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.core.volumes import VolumeSet  # noqa: E402
from prekikoeru.infra.sevenzip.adapter import SevenZip  # noqa: E402
from prekikoeru.infra.sevenzip.errors import (  # noqa: E402
    PK_CORRUPT,
    PK_PASSWORD,
    PK_VOLUME_INCOMPLETE,
    PasswordRejected,
    SevenZipCancelled,
    SevenZipFailed,
    SevenZipNotFound,
    SevenZipTimeout,
    classify_exit,
)
from prekikoeru.infra.sevenzip.runner import ProcessResult  # noqa: E402

LISTING = """\
--
Path = test.zip
Type = zip
Physical Size = 149

----------
Path = a.txt
Size = 5
Packed Size = 5
Attributes = A
Encrypted = -
CRC = 3610A686
Method = Store
"""


class FakeRunner:
    def __init__(self, result=None, lines=None, error=None):
        self.result = result or ProcessResult(0)
        self.lines = lines or []
        self.error = error
        self.calls = []

    def run(self, args, **kwargs):
        self.calls.append((list(args), kwargs))
        if self.error is not None:
            raise self.error
        for line in self.lines:
            callback = kwargs.get("on_stdout_line")
            if callback is not None:
                callback(line)
        return self.result


class SevenZipListTest(unittest.TestCase):
    def test_list_args_and_parse(self):
        runner = FakeRunner(ProcessResult(0, stdout=LISTING))
        zip_client = SevenZip(Path("7z.exe"), runner=runner)
        info = zip_client.list(Path("test.zip"))
        self.assertEqual(info.format, "zip")
        self.assertEqual(info.entries[0].path, "a.txt")
        args = runner.calls[0][0]
        self.assertEqual(args[0], "7z.exe")
        self.assertEqual(args[1], "l")
        self.assertIn("-slt", args)
        self.assertIn("-sccUTF-8", args)
        self.assertEqual(args[-1], "test.zip")
        self.assertNotIn("-psecret", args)

    def test_list_force_type_adds_t(self):
        runner = FakeRunner(ProcessResult(0, stdout=LISTING))
        zip_client = SevenZip(Path("7z.exe"), runner=runner)
        zip_client.list(Path("hidden.mp4"), force_type=True)
        args = runner.calls[0][0]
        self.assertIn("-t#", args)
        self.assertLess(args.index("-t#"), args.index("hidden.mp4"))

    def test_list_password_arg(self):
        runner = FakeRunner(ProcessResult(0, stdout=LISTING))
        zip_client = SevenZip(Path("7z.exe"), runner=runner)
        zip_client.list(Path("test.zip"), password="secret")
        args = runner.calls[0][0]
        self.assertIn("-psecret", args)

    def test_list_wrong_password(self):
        runner = FakeRunner(ProcessResult(2, stderr="ERROR: Wrong password"))
        zip_client = SevenZip(Path("7z.exe"), runner=runner)
        with self.assertRaises(PasswordRejected) as ctx:
            zip_client.list(Path("test.7z"), password="bad")
        self.assertEqual(ctx.exception.code, PK_PASSWORD)

    def test_list_corrupt(self):
        runner = FakeRunner(ProcessResult(2, stderr="Cannot open the file as archive"))
        zip_client = SevenZip(Path("7z.exe"), runner=runner)
        with self.assertRaises(SevenZipFailed) as ctx:
            zip_client.list(Path("test.bin"))
        self.assertEqual(ctx.exception.code, PK_CORRUPT)

    def test_list_cancel(self):
        runner = FakeRunner(ProcessResult(0, cancelled=True))
        zip_client = SevenZip(Path("7z.exe"), runner=runner)
        with self.assertRaises(SevenZipCancelled):
            zip_client.list(Path("test.zip"))

    def test_list_timeout(self):
        runner = FakeRunner(ProcessResult(0, timed_out=True))
        zip_client = SevenZip(Path("7z.exe"), runner=runner)
        with self.assertRaises(SevenZipTimeout):
            zip_client.list(Path("test.zip"))

    def test_list_runner_not_found(self):
        runner = FakeRunner(error=OSError("no 7z"))
        zip_client = SevenZip(Path("7z.exe"), runner=runner)
        with self.assertRaises(SevenZipNotFound):
            zip_client.list(Path("test.zip"))


    def test_shift_jis_zip_uses_codepage(self):
        runner = FakeRunner(ProcessResult(0, stdout=LISTING))
        client = SevenZip(Path("7z.exe"), runner=runner, encoding="shift_jis")
        client.list(Path("test.zip"))
        self.assertIn("-mcp=932", runner.calls[0][0])
        with tempfile.TemporaryDirectory() as tmp:
            client.extract(Path("test.zip"), Path(tmp), codepage=932)
        self.assertIn("-mcp=932", runner.calls[1][0])

    def test_auto_retries_shift_jis_on_mojibake(self):
        mojibake = LISTING.replace("a.txt", "‚±‚ê.txt")
        runner = SequenceRunner(
            [ProcessResult(0, stdout=mojibake), ProcessResult(0, stdout=LISTING)]
        )
        client = SevenZip(Path("7z.exe"), runner=runner)
        info = client.list(Path("test.zip"))
        self.assertEqual(info.codepage, 932)
        self.assertEqual(info.entries[0].path, "a.txt")
        self.assertEqual(len(runner.calls), 2)

    def test_auto_retries_on_gbk_decoded_shift_jis(self):
        broken = LISTING.replace("a.txt", "偍傑偗.txt")
        runner = SequenceRunner(
            [ProcessResult(0, stdout=broken), ProcessResult(0, stdout=LISTING)]
        )
        client = SevenZip(Path("7z.exe"), runner=runner)
        info = client.list(Path("test.zip"))
        self.assertEqual(info.codepage, 932)
        self.assertEqual(info.entries[0].path, "a.txt")
        self.assertEqual(len(runner.calls), 2)


class SevenZipExtractTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dest = Path(self._tmp.name) / "out"

    def tearDown(self):
        self._tmp.cleanup()

    def test_extract_args(self):
        runner = FakeRunner(ProcessResult(0))
        zip_client = SevenZip(Path("7z.exe"), runner=runner)
        zip_client.extract(
            Path("a.7z"),
            self.dest,
            password="pw",
            entries=["dir/file.txt"],
        )
        args = runner.calls[0][0]
        self.assertEqual(args[1], "x")
        self.assertIn("-bsp1", args)
        self.assertIn("-sccUTF-8", args)
        self.assertIn("-y", args)
        self.assertIn("-ppw", args)
        self.assertIn(f"-o{self.dest}", args)
        self.assertIn("-spd", args)
        self.assertIn("dir/file.txt", args)
        self.assertTrue(self.dest.is_dir())

    def test_extract_mmt_arg(self):
        runner = FakeRunner(ProcessResult(0))
        zip_client = SevenZip(Path("7z.exe"), runner=runner)
        zip_client.extract(Path("a.7z"), self.dest, mmt=1)
        self.assertIn("-mmt=1", runner.calls[0][0])

    def test_extract_default_has_no_mmt(self):
        runner = FakeRunner(ProcessResult(0))
        zip_client = SevenZip(Path("7z.exe"), runner=runner)
        zip_client.extract(Path("a.7z"), self.dest)
        self.assertFalse(any(arg.startswith("-mmt") for arg in runner.calls[0][0]))

    def test_extract_without_password_has_no_p(self):
        runner = FakeRunner(ProcessResult(0))
        zip_client = SevenZip(Path("7z.exe"), runner=runner)
        zip_client.extract(Path("a.zip"), self.dest)
        args = runner.calls[0][0]
        self.assertFalse(any(arg.startswith("-p") for arg in args))
        self.assertNotIn("-spd", args)

    def test_extract_force_type_adds_t(self):
        runner = FakeRunner(ProcessResult(0))
        zip_client = SevenZip(Path("7z.exe"), runner=runner)
        zip_client.extract(
            Path("hidden.mp4"),
            self.dest,
            entries=["2.zip"],
            force_type=True,
            password_attempt=False,
        )
        args = runner.calls[0][0]
        self.assertIn("-t#", args)
        self.assertLess(args.index("-t#"), args.index("hidden.mp4"))
        self.assertIn("2.zip", args)

    def test_extract_progress(self):
        runner = FakeRunner(
            ProcessResult(0),
            lines=["  0% 1 Open\n", " 45% 3 + dir/file.wav\n", "100% 2 - other.wav\n"],
        )
        zip_client = SevenZip(Path("7z.exe"), runner=runner)
        seen = []
        zip_client.extract(Path("a.7z"), self.dest, on_progress=seen.append)
        self.assertEqual([p.percent for p in seen], [0, 45, 100])
        self.assertEqual(seen[1].current_file, "dir/file.wav")
        self.assertEqual(seen[2].current_file, "other.wav")
        self.assertEqual(seen[0].message, "Open")

    def test_extract_wrong_password_rejected(self):
        runner = FakeRunner(
            ProcessResult(2, stderr="ERROR: Wrong password? : a.7z"),
        )
        zip_client = SevenZip(Path("7z.exe"), runner=runner)
        with self.assertRaises(PasswordRejected):
            zip_client.extract(
                Path("a.7z"),
                self.dest,
                password="bad",
                password_attempt=True,
            )

    def test_extract_corrupt(self):
        runner = FakeRunner(ProcessResult(2, stderr="Data Error"))
        zip_client = SevenZip(Path("7z.exe"), runner=runner)
        with self.assertRaises(SevenZipFailed) as ctx:
            zip_client.extract(Path("a.7z"), self.dest)
        self.assertEqual(ctx.exception.code, PK_CORRUPT)

    def test_extract_missing_volume(self):
        runner = FakeRunner(ProcessResult(2, stderr="Unexpected end of archive"))
        zip_client = SevenZip(Path("7z.exe"), runner=runner)
        with self.assertRaises(SevenZipFailed) as ctx:
            zip_client.extract(Path("a.7z.001"), self.dest)
        self.assertEqual(ctx.exception.code, PK_VOLUME_INCOMPLETE)

    def test_extract_cancel(self):
        runner = FakeRunner(ProcessResult(0, cancelled=True))
        zip_client = SevenZip(Path("7z.exe"), runner=runner)
        with self.assertRaises(SevenZipCancelled):
            zip_client.extract(Path("a.7z"), self.dest)

    def test_extract_timeout(self):
        runner = FakeRunner(ProcessResult(0, timed_out=True))
        zip_client = SevenZip(Path("7z.exe"), runner=runner)
        with self.assertRaises(SevenZipTimeout):
            zip_client.extract(Path("a.7z"), self.dest)


if __name__ == "__main__":
    unittest.main()


SPLIT_LISTING = """\
--
Path = arc.7z.001
Type = Split
Physical Size = 100
Volumes = 2
Total Physical Size = 200
----
Path = arc.7z
Size = 200
--
Path = arc.7z
Type = 7z
Physical Size = 200
Solid = -

----------
Path = a.txt
Size = 5
Attributes = A
Encrypted = -
"""


class SequenceRunner:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def run(self, args, **kwargs):
        self.calls.append(list(args))
        return self.results.pop(0)


class SevenZipPrepareTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _touch(self, *names):
        for name in names:
            (self.dir / name).write_bytes(b"x")

    def test_prepare_selects_first_num_volume(self):
        self._touch("arc.7z.001", "arc.7z.002")
        runner = SequenceRunner([ProcessResult(0, stdout=SPLIT_LISTING)])
        client = SevenZip(Path("7z.exe"), runner=runner)
        with client.prepare(self.dir / "arc.7z.002") as prepared:
            self.assertEqual(prepared.path.name, "arc.7z.001")
            self.assertEqual(prepared.info.path, self.dir / "arc.7z.002")
            self.assertEqual(prepared.volume_set.count, 2)
        self.assertEqual(runner.calls[0][-1], str(self.dir / "arc.7z.001"))

    def test_prepare_rejects_missing_volume_before_running(self):
        self._touch("arc.7z.001", "arc.7z.003")
        runner = SequenceRunner([])
        client = SevenZip(Path("7z.exe"), runner=runner)
        with self.assertRaises(SevenZipFailed) as ctx:
            client.prepare(self.dir / "arc.7z.001")
        self.assertEqual(ctx.exception.code, PK_VOLUME_INCOMPLETE)
        self.assertEqual(runner.calls, [])

    def test_prepare_numeric_suffix_single_archive_is_standalone(self):
        # 防在线解压随意改的后缀：RJ01749222.77 其实是完整单包，不能按缺 1~76 卷拒解。
        (self.dir / "RJ01749222.77").write_bytes(b"7z\xbc\xaf\x27\x1c")
        runner = SequenceRunner([ProcessResult(0, stdout=LISTING)])
        client = SevenZip(Path("7z.exe"), runner=runner)
        with client.prepare(self.dir / "RJ01749222.77") as prepared:
            self.assertEqual(prepared.path.name, "RJ01749222.77")
            self.assertIsNone(prepared.volume_set)
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(runner.calls[0][-1], str(self.dir / "RJ01749222.77"))

    def test_prepare_numeric_suffix_unreadable_still_reports_missing_volumes(self):
        (self.dir / "RJ01749222.77").write_bytes(b"not an archive")
        runner = SequenceRunner(
            [ProcessResult(2, stderr="Cannot open the file as archive")]
        )
        client = SevenZip(Path("7z.exe"), runner=runner)
        with self.assertRaises(SevenZipFailed) as ctx:
            client.prepare(self.dir / "RJ01749222.77")
        self.assertEqual(ctx.exception.code, PK_VOLUME_INCOMPLETE)
        self.assertIn("分卷不完整", ctx.exception.message)
        self.assertEqual(len(runner.calls), 1)

    def test_materialize_renamed_volumes_keeps_sources(self):
        (self.dir / "rename.bat").write_text(
            "ren *.114514 *.7z.001\nren *.1919 *.7z.002\nren *.810 *.7z.003\n",
            encoding="ascii",
        )
        first = self.dir / "0721.114514"
        first.write_bytes(b"7z\xbc\xaf\x27\x1c" + b"\x00" * 8)
        (self.dir / "0721.1919").write_bytes(b"\x00" * 12)
        (self.dir / "0721.810").write_bytes(b"\x00" * 4)
        client = SevenZip(Path("7z.exe"), runner=SequenceRunner([]))
        result = client._materialize_renamed_volumes(first)
        self.assertIsNotNone(result)
        entry, temp_dir = result
        try:
            self.assertEqual(entry.name, "0721.7z.001")
            self.assertEqual(temp_dir.parent, self.dir)
            self.assertEqual((temp_dir / "0721.7z.003").stat().st_size, 4)
            self.assertTrue(first.exists())
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_missing_text_compresses_thousands_of_numbers(self):
        missing = tuple(range(1, 810)) + tuple(range(811, 1919))
        volume = VolumeSet(
            kind="numeric",
            family="arc",
            entry_point=Path("arc.001"),
            paths=(),
            numbers=(810, 1919),
            missing=missing,
        )
        text = SevenZip._missing_text(volume)
        self.assertIn("1-809", text)
        self.assertIn("811-1918", text)
        self.assertLess(len(text), 120)

    def test_prepare_zip_legacy_uses_zip_entry(self):
        self._touch("arc.z01", "arc.z02", "arc.zip")
        listing = SPLIT_LISTING.replace("arc.7z.001", "arc.zip").replace("Volumes = 2", "Volumes = 3")
        runner = SequenceRunner([ProcessResult(0, stdout=listing)])
        client = SevenZip(Path("7z.exe"), runner=runner)
        with client.prepare(self.dir / "arc.z01") as prepared:
            self.assertEqual(prepared.path.name, "arc.zip")
        self.assertEqual(runner.calls[0][-1], str(self.dir / "arc.zip"))

    def test_rar_fallback_uses_temp_dir(self):
        self._touch("arc.part01.rar", "arc.part02.rar")
        runner = SequenceRunner(
            [
                ProcessResult(2, stderr="Cannot open the file as archive"),
                ProcessResult(0, stdout=SPLIT_LISTING),
            ]
        )
        client = SevenZip(Path("7z.exe"), runner=runner)
        with client.prepare(self.dir / "arc.part01.rar") as prepared:
            self.assertIsNotNone(prepared.temp_dir)
            self.assertEqual(prepared.temp_dir.parent, self.dir)
            self.assertTrue(prepared.temp_dir.name.startswith(".pkvol-rar-"))
            self.assertTrue(prepared.path.name.endswith(".part01.rar"))
            self.assertEqual(prepared.info.path, self.dir / "arc.part01.rar")
            temp_dir = prepared.temp_dir
        self.assertFalse(temp_dir.exists())
        self.assertEqual(len(runner.calls), 2)

    def test_rar_password_failure_does_not_fallback(self):
        self._touch("arc.part01.rar", "arc.part02.rar")
        runner = SequenceRunner([ProcessResult(2, stderr="Wrong password")])
        client = SevenZip(Path("7z.exe"), runner=runner)
        with self.assertRaises(PasswordRejected):
            client.prepare(self.dir / "arc.part01.rar", password="bad")
        self.assertEqual(len(runner.calls), 1)

    def test_volume_count_mismatch(self):
        self._touch("arc.7z.001", "arc.7z.002")
        runner = SequenceRunner([ProcessResult(0, stdout=SPLIT_LISTING)])
        client = SevenZip(Path("7z.exe"), runner=runner)
        # 伪造报告 3 卷，实际 2 卷
        listing = SPLIT_LISTING.replace("Volumes = 2", "Volumes = 3")
        runner.results[0] = ProcessResult(0, stdout=listing)
        with self.assertRaises(SevenZipFailed) as ctx:
            client.prepare(self.dir / "arc.7z.001")
        self.assertEqual(ctx.exception.code, PK_VOLUME_INCOMPLETE)


    def test_obfuscated_split_materialized(self):
        (self.dir / "1919.701").write_bytes(b"PK\x07\x08payload")
        (self.dir / "1919.702").write_bytes(b"payload2")
        main = self.dir / "1919.7删z"
        main.write_bytes(b"payload3")
        runner = SequenceRunner([ProcessResult(0, stdout=LISTING)])
        client = SevenZip(Path("7z.exe"), runner=runner)
        prepared = client.prepare(main)
        self.assertEqual(prepared.path.name, "1919.zip")
        self.assertIsNotNone(prepared.temp_dir)
        self.assertEqual(prepared.temp_dir.parent, self.dir)
        self.assertTrue(prepared.temp_dir.name.startswith(".pkvol-obf-"))
        self.assertTrue((prepared.temp_dir / "1919.z01").exists())
        self.assertTrue((prepared.temp_dir / "1919.z02").exists())
        self.assertTrue((prepared.temp_dir / "1919.zip").exists())
        self.assertTrue(runner.calls[0][-1].endswith("1919.zip"))
        temp_dir = prepared.temp_dir
        prepared.close()
        self.assertFalse(temp_dir.exists())

    def test_prepare_with_passwords_materializes_obfuscated_volumes_only_once(self):
        (self.dir / "1919.701").write_bytes(b"PK\x07\x08payload")
        (self.dir / "1919.702").write_bytes(b"payload2")
        main = self.dir / "1919.7删z"
        main.write_bytes(b"payload3")
        runner = SequenceRunner(
            [
                ProcessResult(2, stderr="Wrong password"),
                ProcessResult(2, stderr="Wrong password"),
                ProcessResult(0, stdout=LISTING),
            ]
        )
        client = SevenZip(Path("7z.exe"), runner=runner)
        seen_attempts = []
        prepared, matched = client.prepare_with_passwords(
            main,
            [None, "bad", "good"],
            on_attempt=lambda idx, total, pw: seen_attempts.append((idx, total, pw)),
        )
        try:
            self.assertEqual(matched, "good")
            self.assertEqual(seen_attempts, [(1, 3, None), (2, 3, "bad"), (3, 3, "good")])
            # 三次 list 调用必须复用同一个临时物化目录，不重复建目录或复制分卷
            self.assertEqual(len({call[-1] for call in runner.calls}), 1)
            self.assertEqual(prepared.temp_dir.parent, self.dir)
            temp_dir = prepared.temp_dir
        finally:
            prepared.close()
        self.assertFalse(temp_dir.exists())

    def test_mixed_obfuscated_zip_volumes_materialized_to_zip_001_006(self):
        for idx in range(1, 6):
            (self.dir / f"114514.z.{idx:03d}").write_bytes(
                (b"PK\x03\x04" if idx == 1 else b"\x00\x00\x00\x00") + b"x" * 60
            )
        (self.dir / "114514.z i p.006").write_bytes(b"y" * 20)
        runner = SequenceRunner([ProcessResult(0, stdout=SPLIT_LISTING)])
        client = SevenZip(Path("7z.exe"), runner=runner)
        with client.prepare(self.dir / "114514.z.001") as prepared:
            self.assertEqual(prepared.path.name, "114514.zip.001")
            self.assertIsNotNone(prepared.temp_dir)
            self.assertEqual(prepared.temp_dir.parent, self.dir)
            for idx in range(1, 7):
                self.assertTrue((prepared.temp_dir / f"114514.zip.{idx:03d}").exists())
            self.assertTrue(runner.calls[0][-1].endswith("114514.zip.001"))
            temp_dir = prepared.temp_dir
        self.assertFalse(temp_dir.exists())

    def test_list_stdout_unexpected_end_is_volume_incomplete_not_password(self):
        archive = self.dir / "broken.z.001"
        archive.write_bytes(b"PK\x03\x04" + b"x" * 20)
        stdout = (
            "Listing archive: broken.z.001\n\n"
            "--\n"
            "Path = broken.z\n"
            "Type = zip\n"
            "ERRORS:\n"
            "Unexpected end of archive\n"
            "Physical Size = 100\n"
        )
        runner = SequenceRunner([ProcessResult(2, stdout=stdout, stderr="")])
        client = SevenZip(Path("7z.exe"), runner=runner)
        with self.assertRaises(SevenZipFailed) as ctx:
            client.list(archive, password="secret")
        self.assertEqual(ctx.exception.code, PK_VOLUME_INCOMPLETE)


class ExitCodeTest(unittest.TestCase):
    def test_255_break_without_password_is_missing_password(self):
        error = classify_exit(255, "Break signaled", password_attempt=False)
        self.assertIsInstance(error, PasswordRejected)

    def test_255_break_with_password_is_cancelled(self):
        error = classify_exit(255, "Break signaled", password_attempt=True)
        self.assertIsInstance(error, SevenZipCancelled)
