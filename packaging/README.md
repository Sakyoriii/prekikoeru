# 打包 GUI（onedir）

Web 版（先构建 `../web/dist/index.html`，在本目录执行）：

```powershell
powershell -ExecutionPolicy Bypass -File build_web.ps1
```

> **脚本编码必须是 UTF-8 with BOM。** Windows PowerShell 5.1 按系统 ANSI(936) 读无 BOM 的 `.ps1`，
> 中文字节被误配后可能连行尾换行一起吃掉，把下一行代码并进注释（`$DataDir` 变 null、`Test-Path`
> 报“参数为 null”就是这么来的）。改脚本后别用「UTF-8 无 BOM」另存。
>
> PyInstaller 缓存目录若因权限报 `WinError 5`，可用 `PYINSTALLER_CONFIG_DIR` 指到可写目录再构建。

Qt 版见下方。

需要先有可用的 Qt venv（本仓库用 `_progtest/qtvenv2`），并安装 PyInstaller：

```powershell
..\_progtest\qtvenv2\Scripts\python.exe -m pip install pyinstaller
```

然后在本目录运行：

```powershell
powershell -ExecutionPolicy Bypass -File .\build_gui.ps1
```

产物在 `dist\prekikoeru\prekikoeru.exe`。打包版默认数据在 `dist\prekikoeru\data\`；`build_gui.ps1` 会在 `--clean` 前备份、构建后恢复这个目录。

> 分发/移动时必须复制**整个 `prekikoeru` 文件夹**（onedir），只拷 exe 会因缺少 Qt6Core.dll、base_library.zip 等依赖而静默退出。用资源管理器复制大目录中断时尤其容易只复制一部分文件。

图标：`packaging\icon.ico`（由 `icon.png` 生成），spec 同时用于 exe 图标和窗口图标。

> DSH 沙箱里 PyInstaller 会因 `os.pipe()` 被拒绝而报 `WinError 5`，请在普通 PowerShell 里构建。

## 7z 分发

- 只探测已安装：不做事，`find_7z` 会依次查配置、PATH、`tools/7z`、注册表、Program Files。
- 便携捆绑：把 `7z.exe` / `7z.dll` 放到项目根 `tools\7z\`，spec 会自动带进产物 `tools\7z\`，运行时优先命中。
- 也可以在设置里把 `extraction.sevenzip_path` 指向具体 exe。

## 便携模式

- 启动参数 `--portable`，或把 `data\` 目录放在 exe 同目录；`PREKIKOERU_DATA` 环境变量优先级最高。
