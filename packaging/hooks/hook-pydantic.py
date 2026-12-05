# -*- mode: python ; coding: utf-8 -*-
"""覆盖 pyinstaller-hooks-contrib 里的 hook-pydantic.py。

那版 hook 是给 pydantic v1 写的：它读 `pydantic.compiled` 判断是否编译版，
而 pydantic v2 没有这个属性，post-graph 阶段直接抛

    AttributeError: Failed to retrieve attribute compiled from module pydantic

构建因此中断。v2 的包结构本来就靠 collect_submodules 能收全，不再需要
"编译版"这个分支，所以这里只做收集。
"""

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

hiddenimports = collect_submodules("pydantic")
datas = collect_data_files("pydantic")
