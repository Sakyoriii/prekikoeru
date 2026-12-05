from __future__ import annotations

import io
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

_ICON_SIZES = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)]
_DESKTOP_INI = """[.ShellClassInfo]
IconResource="{icon}",0
[ViewState]
Mode=
Vid=
FolderType=StorageProviderGeneric
"""
_FILE_ATTRIBUTE_HIDDEN = 0x2
_FILE_ATTRIBUTE_SYSTEM = 0x4


class IconError(Exception):
    pass


@dataclass
class IconResult:
    folder: Path
    icon: Optional[Path] = None
    desktop_ini: Optional[Path] = None
    created: bool = False


def _set_hidden_system(path: Path) -> bool:
    """Windows 上给文件加隐藏+系统属性；失败不抛，交给调用方只记 warning。"""
    if os.name != "nt":
        return False
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        attrs = kernel32.GetFileAttributesW(str(path))
        if attrs == 0xFFFFFFFF:
            return False
        return bool(
            kernel32.SetFileAttributesW(
                str(path),
                attrs | _FILE_ATTRIBUTE_HIDDEN | _FILE_ATTRIBUTE_SYSTEM,
            )
        )
    except (AttributeError, OSError):
        return False


def _square_rgba(image):
    from PIL import Image

    if image.mode != "RGBA":
        image = image.convert("RGBA")
    width, height = image.size
    size = max(width, height, 1)
    canvas = Image.new("RGBA", (size, size), (255, 255, 255, 0))
    canvas.paste(image, ((size - width) // 2, (size - height) // 2))
    return canvas


def write_folder_icon(
    folder: Path,
    rjcode: str,
    cover_url: str,
    *,
    fetch: Callable[[str], bytes],
    remove_jpg: bool = True,
) -> IconResult:
    """下载封面 → 转 .ico → 写 desktop.ini → 加隐藏/系统属性。

    图标失败不是致命错误：调用方（RenameStage）只记 warning，继续改名。
    """
    folder = Path(folder)
    if not folder.is_dir():
        raise IconError(f"作品目录不存在：{folder}")
    if not rjcode:
        raise IconError("缺少 RJ 号，无法命名图标")
    if not cover_url:
        raise IconError("缺少封面地址")

    icon_name = f"@folder-icon-{rjcode}.ico"
    icon_path = folder / icon_name
    jpg_path = folder / "cover.jpg"
    result = IconResult(folder=folder, icon=icon_path)

    if not icon_path.exists():
        try:
            raw = fetch(cover_url)
        except Exception as err:  # 网络异常统一降级为 IconError
            raise IconError(f"下载封面失败：{err}") from err
        try:
            from PIL import Image
        except ImportError as err:  # pragma: no cover - 打包缺失
            raise IconError("缺少 Pillow，无法生成图标") from err

        jpg_path.write_bytes(raw)
        try:
            with Image.open(io.BytesIO(raw)) as image:
                _square_rgba(image).save(icon_path, format="ICO", sizes=_ICON_SIZES)
        except Exception as err:
            try:
                jpg_path.unlink()
            except OSError:
                pass
            raise IconError(f"封面转 ico 失败：{err}") from err
        result.created = True

    ini_path = folder / "desktop.ini"
    if not ini_path.exists():
        ini_path.write_text(_DESKTOP_INI.format(icon=icon_name), encoding="utf-8")
    result.desktop_ini = ini_path

    _set_hidden_system(icon_path)
    _set_hidden_system(ini_path)

    if remove_jpg and result.created and jpg_path.exists():
        jpg_path.unlink()

    return result


def clear_folder_icon(folder: Path) -> None:
    """删除图标相关文件（仅用于测试/重置，不动作品内容）。"""
    folder = Path(folder)
    for name in ("desktop.ini", "cover.jpg"):
        target = folder / name
        if target.exists():
            target.unlink()
    for icon in folder.glob("@folder-icon-*.ico"):
        try:
            icon.unlink()
        except OSError:
            pass
