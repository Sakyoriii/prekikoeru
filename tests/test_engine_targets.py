from pathlib import Path

from prekikoeru.core.scan import resolve_entry_points as resolve_targets


def _touch(path: Path, size: int = 16) -> Path:
    path.write_bytes(b"\0" * size)
    return path


def test_numeric_volumes_collapse_to_entry_point(tmp_path: Path) -> None:
    volumes = [_touch(tmp_path / f"RJ01741028.7z.{n:03d}") for n in (1, 2, 3)]
    targets = resolve_targets([str(p) for p in volumes])
    assert targets == [volumes[0]]


def test_continuation_alone_resolves_to_first_volume(tmp_path: Path) -> None:
    volumes = [_touch(tmp_path / f"set.7z.{n:03d}") for n in (1, 2)]
    targets = resolve_targets([str(volumes[1])])
    assert targets == [volumes[0]]


def test_plain_archive_stays_itself(tmp_path: Path) -> None:
    single = _touch(tmp_path / "RJ01000001.zip")
    targets = resolve_targets([str(single)])
    assert targets == [single]


def test_folder_is_kept_as_is(tmp_path: Path) -> None:
    folder = tmp_path / "dump"
    folder.mkdir()
    assert resolve_targets([str(folder)]) == [folder]


def test_duplicates_and_blank_entries_are_dropped(tmp_path: Path) -> None:
    volumes = [_touch(tmp_path / f"dup.7z.{n:03d}") for n in (1, 2)]
    targets = resolve_targets(["", str(volumes[0]), str(volumes[1]), "   "])
    assert targets == [volumes[0]]


def test_rar_parts_collapse(tmp_path: Path) -> None:
    parts = [_touch(tmp_path / f"work.part{n}.rar") for n in (1, 2, 3)]
    targets = resolve_targets([str(p) for p in parts])
    assert targets == [parts[0]]
