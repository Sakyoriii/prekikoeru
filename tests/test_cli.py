from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.cli import EXIT_FAILED, EXIT_OK, expand_inputs, main  # noqa: E402
from prekikoeru.core.appdirs import default_root  # noqa: E402


def run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


class ExpandInputsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def touch(self, *names):
        for name in names:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x")

    def test_directory_expands_only_first_volumes(self):
        self.touch(
            "a.7z.001",
            "a.7z.002",
            "b.part1.rar",
            "b.part2.rar",
            "c.rar",
            "c.r00",
            "d.zip",
            "d.z01",
            "e.zip.001",
            "e.zip.002",
            "note.txt",
        )
        names = sorted(path.name for path in expand_inputs([str(self.root)]))
        self.assertEqual(names, ["a.7z.001", "b.part1.rar", "c.rar", "d.zip", "e.zip.001"])

    def test_explicit_file_is_kept_even_if_volume_like(self):
        self.touch("single.7z.002")
        names = [path.name for path in expand_inputs([str(self.root / "single.7z.002")])]
        self.assertEqual(names, ["single.7z.002"])

    def test_deduplicates(self):
        self.touch("a.7z")
        paths = expand_inputs([str(self.root / "a.7z"), str(self.root)])
        self.assertEqual(len(paths), 1)

    def test_missing_path_raises(self):
        with self.assertRaises(FileNotFoundError):
            expand_inputs([str(self.root / "nope")])


class CommandTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "data"

    def test_prekikoeru_data_env_overrides_default_root(self):
        with mock.patch.dict(os.environ, {"PREKIKOERU_DATA": str(self.root)}):
            self.assertEqual(default_root(), self.root)

    def test_frozen_default_root_is_exe_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "prekikoeru.exe"
            with mock.patch.object(sys, "frozen", True, create=True), mock.patch.object(
                sys, "executable", str(exe)
            ), mock.patch.dict(os.environ, {"PREKIKOERU_DATA": ""}):
                self.assertEqual(default_root(), Path(tmp) / "data")

    def test_config_check_creates_and_validates_default(self):
        result, out, _err = run_cli(["config-check", "--root", str(self.root)])
        self.assertEqual(result, EXIT_OK)
        self.assertTrue((self.root / "config.yaml").exists())
        self.assertIn("配置有效", out)

    def test_cache_clear(self):
        result, out, _err = run_cli(["cache-clear", "--root", str(self.root)])
        self.assertEqual(result, EXIT_OK)
        self.assertTrue((self.root / "cache.db").exists())
        self.assertIn("已清空", out)

    def test_migrate_imports_config_and_passwords_without_cache(self):
        old = self.root.parent / "old-project"
        old.mkdir(parents=True)
        (old / "config.yaml").write_text(
            """\
version: 1
path:
  output: D:/old-output
  recycle: D:/old-recycle
renamer_template: "[rjcode][maker_name] work_name"
renamer_delimeter: " "
scraper_locale: zh_cn
scaner_max_depth: 2
""",
            encoding="utf-8",
        )
        (old / "password.txt").write_text(
            "secret-one\t2024-01-01T00:00:00\t5\t2024-02-01T00:00:00\n",
            encoding="utf-8",
        )
        (old / "cache.db").write_bytes(b"old-cache")

        result, out, err = run_cli(["migrate", str(old), "--root", str(self.root)])
        self.assertEqual(result, EXIT_OK, err)
        self.assertIn("已跳过旧 DLsite cache.db", out)

        from prekikoeru.core.config import load_config
        from prekikoeru.core.passwords import PasswordLibrary

        config = load_config(self.root / "config.yaml").config
        self.assertEqual(config.paths.output, "D:/old-output")
        self.assertEqual(config.renaming.template, "[{rjcode}][{maker_name}] {work_name}")
        self.assertEqual(config.renaming.scan_depth, 2)

        library = PasswordLibrary.load(self.root / "passwords.json")
        self.assertIsNotNone(library.find("secret-one"))
        self.assertEqual(library.find("secret-one").hits, 5)

    def test_diagnose_exports_zip(self):
        target = Path(self._tmp.name) / "diag.zip"
        result, out, err = run_cli(
            ["diagnose", "--root", str(self.root), "--output", str(target)]
        )
        self.assertEqual(result, EXIT_OK, err)
        self.assertTrue(target.exists())
        self.assertIn("诊断包已导出", out)

    def test_rename_missing_dir_fails(self):
        result, _out, err = run_cli(
            ["rename", str(Path(self._tmp.name) / "nope"), "--root", str(self.root)]
        )
        self.assertEqual(result, EXIT_FAILED)
        self.assertIn("不是目录", err)

    def test_unknown_command(self):
        with self.assertRaises(SystemExit):
            run_cli(["nope"])


if __name__ == "__main__":
    unittest.main()
