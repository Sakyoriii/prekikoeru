from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.core.encoding import recover_mojibake_name, repair_mojibake_tree  # noqa: E402
from prekikoeru.infra.sevenzip.adapter import SevenZip  # noqa: E402
from prekikoeru.core.models import ArchiveEntry, ArchiveInfo  # noqa: E402


class RecoverNameTest(unittest.TestCase):
    def test_gbk_decoded_shift_jis_is_recovered(self):
        cases = {
            "偍傑偗.txt": "おまけ.txt",
            "偼偠傔偵偍撉傒偔偩偝偄.txt": "はじめにお読みください.txt",
            "杮曇壒惡": "本編音声",
        }
        for broken, fixed in cases.items():
            self.assertEqual(recover_mojibake_name(broken), fixed)

    def test_normal_names_are_untouched(self):
        for name in ("おまけ.txt", "本編音声", "中文文件名.txt", "readme.txt"):
            self.assertIsNone(recover_mojibake_name(name), name)

    def test_adapter_score_prefers_correct_cp932_listing(self):
        broken = ArchiveInfo(
            entries=[ArchiveEntry(path="偍傑偗.txt", size=1)],
            format="zip",
        )
        fixed = ArchiveInfo(
            entries=[ArchiveEntry(path="おまけ.txt", size=1)],
            format="zip",
        )
        self.assertLess(SevenZip._name_score(broken), SevenZip._name_score(fixed))


class RepairTreeTest(unittest.TestCase):
    def test_dry_run_then_repair_nested_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "偍傑偗"
            folder.mkdir()
            (folder / "偼偠傔偵偍撉傒偔偩偝偄.txt").write_text("hello", encoding="utf-8")
            (root / "杮曇壒惡").write_text("voice", encoding="utf-8")

            preview = repair_mojibake_tree(root, dry_run=True)
            self.assertEqual(len(preview), 3)
            self.assertTrue(folder.exists())

            changes = repair_mojibake_tree(root)
            self.assertEqual(len(changes), 3)
            repaired_folder = root / "おまけ"
            self.assertTrue(repaired_folder.is_dir())
            self.assertEqual(
                (repaired_folder / "はじめにお読みください.txt").read_text(encoding="utf-8"),
                "hello",
            )
            self.assertEqual((root / "本編音声").read_text(encoding="utf-8"), "voice")

    def test_collision_gets_unique_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "偍傑偗.txt").write_text("broken", encoding="utf-8")
            (root / "おまけ.txt").write_text("existing", encoding="utf-8")
            repair_mojibake_tree(root)
            names = sorted(path.name for path in root.iterdir())
            self.assertEqual(len(names), 2)
            self.assertIn("おまけ.txt", names)
            self.assertTrue(any(name.startswith("おまけ") and name != "おまけ.txt" for name in names))


if __name__ == "__main__":
    unittest.main()
