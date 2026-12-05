# 打包桌面版（Web UI / onedir）

> **界面栈说明（2026-12-05）**：V2.1 已正式放弃并移除 PySide6/Qt 界面层，不再保留 `build_gui.ps1` / `prekikoeru.spec`。桌面版统一打包 `pywebview + React` 单文件界面。

先在 `../web` 构建产出 `../web/dist/index.html`，再在本目录执行：

```powershell
powershell -ExecutionPolicy Bypass -File .\build_web.ps1
```

> **脚本编码必须是 UTF-8 with BOM。** Windows PowerShell 5.1 按系统 ANSI(936) 读无 BOM 的 `.ps1`，
> 中文字节被误配后可能连行尾换行一起吃掉，把下一行代码并进注释（`$DataDir` 变 null、`Test-Path`
> 报“参数为 null”就是这么来的）。改脚本后别用「UTF-8 无 BOM」另存。
>
> PyInstaller 缓存目录若因权限报 `WinError 5`，可用 `PYINSTALLER_CONFIG_DIR` 指到可写目录再构建。

产物在 `dist\prekikoeru\prekikoeru.exe`（前端位于 `dist\prekikoeru\ui\index.html`）。打包版默认数据在 `dist\prekikoeru\data\`；`build_web.ps1` 会在 `--clean` 前备份、构建后恢复这个目录。另配有自包含安装器源码 `packaging\installer\Installer.cs`（内嵌 `payload.zip`）。

## 一键安装包 / 卸载程序

onedir 产物之后，再跑一次（需要 .NET Framework 4.x 的 `csc.exe`，路径脚本自动探测）：

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build_installer.ps1
```

它做三件事：

1. 编译 `packaging\installer\Uninstaller.cs` → `dist\prekikoeru\uninstall.exe`（随安装版一起分发）；
2. 打 `dist\payload.zip`（供 `setup.exe` 内嵌，含 `uninstall.exe`）与 `dist\release\prekikoeru-V<版本>-win64-portable.zip`（顶层包一层 `prekikoeru/` 目录，**排除 `uninstall.exe`** 与 `data\` / `.md`）；
3. 用 `Installer.cs` + 内嵌 payload 编译 `dist\release\prekikoeru-V<版本>-win64-setup.exe`，并写 `SHA256SUMS.txt`。

安装/卸载行为：

- 安装：解包到选定目录（若浏览选择非空父目录会自动追加 `\prekikoeru`）并写入 `.install-manifest.txt` 清单 → 可选建桌面/开始菜单快捷方式 → 写 `HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\prekikoeru`（「应用和功能」里可见）。
- 卸载：`<安装目录>\uninstall.exe`，会关掉正在运行的 `prekikoeru.exe`、删快捷方式与注册表项、**严格按 `.install-manifest.txt` 清单删程序文件与空子目录**（绝不误删同目录旁路文件）；弹窗询问**是否同时删除 `data\`**（配置/密码库/去重记录），默认保留。卸载器最后用一个延迟 cmd 删自己（并在目录完全为空时移除空目录）。
- 静默：`setup.exe /S /DIR=<目录> /NOSHORTCUTS /NORUN`；`uninstall.exe /quiet [/deletedata] /dir=<目录>`。
- 若安装器发现当前进程对默认目录没有写权限（例如从沙箱/受控终端启动），会自动通过资源管理器重新拉起自己（`/RELAUNCHED` 防循环）；仍然失败才报错。

> 安装器是 GUI 子系统程序：在 DSH 这类沙箱里直接执行会挂起（拿不到窗口站），请从资源管理器双击或在普通终端里运行。


> 分发/移动时必须复制**整个 `prekikoeru` 文件夹**（onedir），只拷 exe 会因缺少运行库、`base_library.zip` 或 `ui\index.html` 而无法启动。用资源管理器复制大目录中断时尤其容易只复制一部分文件。

图标：`packaging\icon.ico`（由 `icon.png` 生成），spec 同时用于 exe 图标和窗口图标。

> DSH 沙箱里 PyInstaller 会因 `os.pipe()` 被拒绝而报 `WinError 5`，请在普通 PowerShell 里构建。

## 7z 分发

- 只探测已安装：不做事，`find_7z` 会依次查配置、PATH、`tools/7z`、注册表、Program Files。
- 便携捆绑：把 `7z.exe` / `7z.dll` 放到项目根 `tools\7z\`，spec 会自动带进产物 `tools\7z\`，运行时优先命中。
- 也可以在设置里把 `extraction.sevenzip_path` 指向具体 exe。

## 便携模式

- 启动参数 `--portable`，或把 `data\` 目录放在 exe 同目录；`PREKIKOERU_DATA` 环境变量优先级最高。
