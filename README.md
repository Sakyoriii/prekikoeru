# prekikoeru

**把压缩包变成音声库里命名规整、封面齐全的作品文件夹。**

![Version](https://img.shields.io/badge/version-2.1.0-blue)
![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11%20x64-0078D6)
![Python](https://img.shields.io/badge/python-3.9%2B-3776AB)
![Extractor](https://img.shields.io/badge/extractor-7--Zip-4B5563)
![License](https://img.shields.io/badge/license-MIT-green)
[![CI](https://github.com/Sakyoriii/prekikoeru/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Sakyoriii/prekikoeru/actions/workflows/ci.yml)

面向 Windows 的本地压缩包整理流水线：把从论坛、网盘、群聊收来的——被改过后缀、被分卷、套娃、隐写、加了密码、文件名还全是 Shift-JIS 乱码——压缩包，自动完成 **识别 → 解压 → 修乱码 → 去套娃 → 过滤 → 补 RJ 号 → DLsite 元数据改名**，直接产出可以交给 Kikoeru 入库的目录。

![prekikoeru 主界面：任务树 + 右侧详情抽屉](docs/images/main-window.png)

![任务从排队到完成：进度、实时写盘速度与状态迁移](docs/images/demo-workflow.gif)

**适合这些场景：**

* 攒了多个包，名字全是 `RJ01073321.7z`、`disc2_おまけ.zip`、`新建文件夹`，不想手动改；
* 下载到的是 `.mp4` / `.jpg` / 无后缀的伪装包，解压软件直接不认；
* 大包几十 GB，7z 一顿猛解把磁盘写满、或者解完发现套了三层娃；
* 想按 `[RJxxxxxx][社团] 作品名 (CV xxx)` 统一命名，还要文件夹图标。

> **它只处理本地文件**：不下载资源、不登录网盘或论坛、不提供在线解压。**也不做密码破解**，只按「临时密码 → 自动候选 → 本地密码库」的顺序依次尝试。

---

## 边界说明：它做什么，不做什么

| 它做 | 它不做 |
| --- | --- |
| 识别伪装后缀 / 分卷 / 嵌套 / 隐写包 | 不下载资源、不登录任何站点 |
| 调用本机 7-Zip 解压（含加密包） | 不自研 RAR/7z 解析，不做在线解压 |
| 按你给的密码顺序尝试 | 不做字典撞库或爆破 |
| 修复 Shift-JIS/GBK 乱码文件名 | 不修复损坏的包，不凭空补齐缺卷 |
| 过滤广告、说明、元数据等附属文件 | 不处理 DRM 加密音频 |
| 查 DLsite 元数据并改名、生成文件夹图标 | 不直接接入 Kikoeru 服务端（只整理出适合入库的目录） |

另外两点如实说明：

* **密码库是本地明文**（`passwords.json`），界面不做遮罩，优先保证个人本机使用的便利性——所以别把数据目录放在共享位置。
* **Web 界面依赖 WebView2**（Windows 11 自带，Windows 10 需装 Evergreen Runtime）。

---

## 处理流水线

所有整理动作都在**安全解压落盘之后**按序执行，解压失败不会把半成品混进最终输出目录：

```mermaid
flowchart LR
    A["拖入文件 / 文件夹"] --> B["识别<br/>后缀 / 分卷 / 文件头"]
    B --> C["7z 探测与前置过滤<br/>拦截不需要的条目"]
    C --> D["7-Zip 解压<br/>密码 / 编码 / 并发 / 空间预检"]
    D --> E["修乱码 & 去套娃<br/>CP932 / 单目录拍平"]
    E --> F["补 RJ & 后置过滤<br/>回收站 / 递归子包"]
    F --> G["DLsite 改名 & 封面图标<br/>输出成品目录"]
```

---

## 核心能力

### 1. 复杂封装与魔改包兼容

* **伪装后缀与无扩展名识别**：按「已知压缩包后缀 → 分卷命名 → 文件头（7z / ZIP / RAR magic）」综合判断。后缀被改成 `.jpg`、`.mp4`、`.txt`、`.7删z` 或干脆没有后缀，仍可识别；文件夹扫描只收录确定候选，拿不准的伪装包建议单独拖入文件。
* **全家族分卷归并**：支持 `.7z.001`、`.z01` + `.zip`、`.part1.rar`、`.r00`、`.7删z` + `.701` 以及中间后缀被混淆或不一致的数字分卷（如 `.z.001`–`.005` + `.z i p.006`），拖入任意一卷即自动归并同目录兄弟卷并在同盘临时目录硬链接还原，**不改动原文件**。
* **批处理改名分卷还原**：遇到附带 `ren` 脚本的自定义后缀分卷（如 `.114514` / `.1919` / `.810`），优先**只读解析**同目录 `.bat`（绝不执行）；没有脚本时按文件头与体积启发式推断，并在同卷临时目录用硬链接还原成标准分卷名再解压，**不改动原文件**。
* **智能缺卷判断**：只在开头缺号（例如为了防在线解压改成 `.77` 的单包）时，先尝试直接用 7z 打开，打不开才报缺卷；中间缺号则在启动 7z 前快速失败，不浪费一次解压。
* **套娃递归与级联重试**：解压出的内层压缩包自动生成子任务挂在父任务下，完成后合并回父作品目录；单目录层级自动逐层拍平（最多 20 层），遇到多目录或普通文件时保守停止，避免把多个作品混在一起。点父包重试会自动级联重试其下所有未完成子包而不重复解压父包。
* **视频隐写包解析**：默认对 `.mp4` / `.mkv` 尝试用 `7z -t#` 提取尾部追加的压缩流（优先试 `2.zip`、`2.7z`、`2.rar`），再交给内层包流程继续解压；可在设置里关闭或改扩展名列表。

![任务树：父子套娃层级、状态配色与名称列最右侧的实时写盘速度](docs/images/task-tree.png)

### 2. 密码管理与日文乱码修复

* **RJ 号自动当密码**：自动从任务名、父目录、唯一内层包名、压缩包名中提取 RJ 号与主文件名加入候选，常见「密码就是 RJ 号」的资源无需手动复制。
* **分层密码队列**：按「临时密码（新输入优先）→ 自动候选 → 本地密码库（按命中次数与最近使用排序）」依次尝试。顶栏支持**一行一个**粘贴临时密码并整批应用；密码库支持导入旧版 `password.txt` / JSON 与导出备份。
* **精准补密码**：缺密码的任务进入 `NEEDS_PASSWORD` 状态，补充密码后**只重跑待密码任务**，不影响已完成项。
* **Shift-JIS 乱码还原**：自动识别 Windows 下 Shift-JIS 被误按 GBK 解码的乱码（如 `偍傑偗` → `おまけ`），列目录与落盘后统一按 CP932 修复并自动处理重名；历史已解压目录可用 `prekikoeru fix-encoding` 修复。

![临时密码：一行一个，整批应用到待密码任务](docs/images/temp-passwords.png)

### 3. 批量并发调度与磁盘保护

* **按包结构自动分类并发**：默认 2 个顶层任务并发、全局最多 6 个 7z 进程；探测阶段把包归类为 `MT`（多 block，多线程独占）、`ST-solid`（固实，单进程共享）、`ST-non-solid` 与 `IO`（可按条目并行）。
* **保护小文件与磁盘**：条目并行只在「条目数 ≥ 4 且平均条目大小 ≥ 4 MB（可调）」时触发，小文件包固定单进程解压；加密包在校验密码通过后也支持条目并行（可关）。
* **空间预检与大包串行**：解压前检查目标盘剩余空间（需求 + 512 MB 余量），不足直接报 `PK-1301`；需求超过当前可用空间一半的大包强制串行，避免多个任务同时把盘写满。
* **真实写盘速度与进度兜底**：通过 7z 子进程真实写盘字节采样计算速度（显示在任务行名称列最右侧），并在 7z 管道缓冲时兜底估算进度，避免长时间卡在 1%。
* **去重、崩溃恢复与全局一键控制**：`state.db` 按路径、大小与修改时间记录已处理包，重复拖入直接提示「已处理过」；异常中断重启后未完成任务标记为 `INTERRUPTED`。顶栏主控按钮按「有活动 / 全终止」实时联动，全完成后自动复位为「开始」，仅剩中断/失败/取消/待密码项时支持一键「全部重启」。

### 4. 过滤净化与 DLsite 入库整理

* **前置 + 后置双段过滤**：正则匹配相对路径（可切换为只匹配名称）。前置过滤在解压前就跳过条目、**不落盘**；后置过滤按删除策略清理。默认拦截 `__MACOSX`、`.DS_Store`、`._*` 等 macOS 元数据（它们会占住根层、阻断去套娃拍平），以及无 SE 的 WAV、`効果音カット`、`FULL`、`反転` 等条目；黑名单默认排除 `epub`、`pptx`。
* **可控删除策略**：支持「逻辑回收站（保留原相对路径，重名自动编号） / 永久删除 / 保留」三种；回收站与输出目录跨分区时会主动提示性能影响。
* **DLsite 元数据改名与封面图标**：支持 6/8 位 RJ 号提取（容忍尾部多余数字），自动查询 DLsite 元数据（本地缓存 30 天、限速重试、支持代理与日/简/繁多语言优先级），按自定义模板重命名，并生成文件夹 `.ico` 与 `desktop.ini`（可在设置中关闭）。默认模板：

  ```text
  [{rjcode}][{maker_name}] {work_name} {cv_list}
  ```

* **缺 RJ 友好降级**：查不到作品或缺 RJ 号不算失败——解压结果与子包链完整保留，任务标记为「未匹配 / 待补 RJ」，在行内补填 RJ 后**只重跑改名**，不用重新解压。

![设置页：前置 / 后置过滤规则与正则测试器](docs/images/settings-filter.png)

---

## 快速开始

### 环境要求

| 组件 | 要求 |
| --- | --- |
| 操作系统 | Windows 10 / 11 (x64) |
| WebView2 | Windows 11 自带；Windows 10 需安装 Evergreen Runtime |
| 7-Zip | 7-Zip 24.x（或放入产物目录 `tools\7z\`，或在设置中指定 `7z.exe`） |
| 磁盘空间 | 目标盘留足空间，处理大包建议预留 1.5 倍以上 |
| 源码运行额外依赖 | Python 3.9+、Node.js 20+（用于构建前端） |

### 方式一：下载安装包或便携版（推荐）

从 [Releases](https://github.com/Sakyoriii/prekikoeru/releases) 下载对应产物即可直接使用：

* **安装版（`prekikoeru-V2.1.0-win64-setup.exe`）**：双击选择安装目录（默认 `%LOCALAPPDATA%\Programs\prekikoeru`，避免 `Program Files` 写权限问题），可选创建桌面快捷方式；卸载时按安装清单清理程序文件，并支持选择保留或一并删除 `data/`（配置、密码库与去重记录）。
* **便携版（`prekikoeru-V2.1.0-win64-portable.zip`）**：解压得到 `prekikoeru\` 文件夹，直接运行其中的 `prekikoeru.exe`（数据默认存放在同级 `data/`，不写注册表；移动或备份时请保留整个文件夹）。

### 方式二：从源码运行（可选）

```powershell
git clone https://github.com/Sakyoriii/prekikoeru.git
cd prekikoeru

# 安装 Python 依赖（含 Web 桌面外壳）
python -m venv .venv
.venv\Scripts\pip install -e .[web]

# 构建前端单文件产物（需要 Node.js 20+）
cd web
npm install
npm run build
cd ..

# 启动桌面窗口
.venv\Scripts\prekikoeru-web --root .\data
```

* 若提示找不到前端产物，可用 `--ui web\dist\index.html` 显式指定。
* 默认端口 `8765`；被占用时加 `--port 8766`，或加 `--free-port` 自动换一个。

### 方式三：本地打包（可选）

仓库提供 `packaging/build_web.ps1`（构建 PyInstaller onedir 目录版 `dist/prekikoeru/`）与 `packaging/build_installer.ps1`（生成 `dist/release/` 下的 `setup.exe`、`portable.zip` 与 `SHA256SUMS.txt`）。

* 分发或移动目录版时**必须保留整个 `prekikoeru/` 文件夹**，单独拷出 `.exe` 会因缺少依赖静默退出。
* 需要随包携带 7-Zip 时，把 `7z.exe` / `7z.dll` 放到目录的 `tools\7z\`（运行时优先使用它）。

### 上手流程

1. **添加任务**：把单个/多个压缩包、或者整个下载目录拖进窗口，或点顶部「添加」。
2. **看任务树**：展开查看父子包进度；右侧抽屉实时显示当前步骤、包内结构与错误原因；遇到待密码任务，在顶栏「临时密码」粘贴后应用，或在「密码库」长期保存。
3. **补全与重试**：出现「未匹配 / 待补 RJ」时在行内补填 RJ 即可只重跑改名；失败任务先看抽屉里的错误码提示，再决定重试还是重下。
4. **验收输出**：点「打开输出目录」看成品；逻辑删除的文件可在回收站目录按原结构找回。

![任务详情抽屉：错误码翻译、处理步骤时间线、命中密码与包内结构](docs/images/task-detail.png)

---

## 进阶参考

<details>
<summary><strong>按硬盘与机器配置调整并发</strong></summary>

| 使用场景 | 推荐设置 |
| --- | --- |
| **SSD / NVMe** | 保持默认：`task_workers=2`、`global_7z_limit=6`、开启分类、`st_parallel=6`、`io_parallel=6` |
| **机械硬盘 / 移动硬盘** | `task_workers=1~2`、`io_parallel=1~2`，必要时把 `mmt_st` 设为 `1` |
| **大量小文件包** | 保持默认，程序会自动把并行度压到 1，不会强行拆包 |
| **超大包 + 空间紧缺** | 输出目录与回收站放同一分区；优先留足目标盘空间 |
| **老机器 / 杀软占用高** | `task_workers=1`、`global_7z_limit=3`、`io_parallel=1` |

> 修改 `task_workers` 与 `global_7z_limit` 需重启程序生效；分类开关、ST/IO 上限与 `-mmt` 参数在下一批任务生效。

</details>

<details>
<summary><strong>数据目录与配置文件</strong></summary>

* 默认数据目录：`%LOCALAPPDATA%\prekikoeru`；`--root <目录>` 可指定，`--portable` 则用程序目录下的 `data/`。
* 配置：`config.yaml`（YAML），密码库：`passwords.json`（明文），去重记录：`state.db`（SQLite）。
* 命令行与界面共用同一份配置；`prekikoeru config-check` 可先校验再启动。
* 想换台机器继续用：整个数据目录拷过去即可（`password.txt` / 旧 JSON 也能导入密码库）。

</details>

<details>
<summary><strong>命令行（CLI）用法与退出码</strong></summary>

```powershell
prekikoeru extract <压缩包或目录> [--force] [--workers N] [--global-limit M] [--password xxx]
prekikoeru resume [--workers N] [--global-limit M]
prekikoeru rename <已解压目录>
prekikoeru fix-encoding <已解压目录> [--dry-run]
prekikoeru config-check
prekikoeru migrate <旧项目目录>   # 迁移 config.yaml 与 password.txt（跳过旧 DLsite 缓存）
prekikoeru diagnose [--output diag.zip]
prekikoeru cache-clear
```

* 公共参数：`--config`、`--root`、`--portable`。
* 退出码：`0` 成功；`1` 存在失败任务；`2` 存在待密码或需关注任务；`130` 用户中断。

</details>

<details>
<summary><strong>常见错误码速查</strong></summary>

| 错误码 | 含义 | 处理建议 |
| --- | --- | --- |
| `PK-0001` | 已处理过（去重命中） | 需强制重跑时加 `--force` 或在界面重试 |
| `PK-0002` | 用户跳过 / 删除 | 无需处理 |
| `PK-0003` | 上次退出时任务尚未完成（中断） | 点击行内「恢复」按钮或执行 `prekikoeru resume` 继续处理，也可直接删除 |
| `PK-1001` / `PK-1002` | 未找到 7z 或版本不支持 | 安装 7-Zip 24.x，或在设置中指定路径 |
| `PK-1101` | 压缩包损坏 / CRC 校验失败 | 优先重新下载原包 |
| `PK-1102` | 缺少密码或密码错误 | 在临时密码或密码库补充后重跑 |
| `PK-1103` | 分卷不完整 / 缺卷 | 补齐同目录缺失分卷后重试 |
| `PK-1201` / `PK-1202` | 文件操作失败 / 路径过长 | 检查占用与权限，或缩短输出目录 |
| `PK-1301` / `PK-1302` | 磁盘空间不足 / 内存不足 | 清理目标盘空间或降低并发 |
| `PK-1900` / `PK-1901` | 探测或解压超时 / 已取消 | 检查大包卡顿或杀软拦截，可调大超时 |
| `PK-2000` | 后处理失败（过滤/改名等） | 看详情里的具体原因 |
| `PK-2001` / `PK-2002` | DLsite 元数据失败 / 改名冲突 | 检查网络与代理，或手动处理重名 |
| `PK-2003` | 未匹配到作品（缺 RJ） | 在任务行内补填 RJ，只重跑改名 |

</details>

<details>
<summary><strong>引擎 API（给二次开发 / 自动化）</strong></summary>

界面不是黑盒：`prekikoeru-web` 启动后是一个本机 HTTP + SSE 服务（默认 `http://127.0.0.1:8765`，每次启动生成随机 token 用于鉴权），前端只是它的一个消费者。

* 读取：`/api/snapshot`、`/api/tasks/{id}`、`/api/logs`、`/api/diagnostics`、`/api/about`
* 写入：`POST /api/tasks`、`/api/tasks/{id}/password|retry|rename|rj|skip|cancel`、`/api/session/start|pause|resume`、`PUT /api/settings`
* 实时：`GET /api/events`（SSE，支持 `Last-Event-ID` 续传）

完整字段见 [`docs/ENGINE-API.md`](docs/ENGINE-API.md)。

</details>

---

## 已知限制与常见问题

### 当前验证边界

* **RAR 分卷**：核心归并逻辑已有单元测试与模拟校验，但尚未在装有 WinRAR 的真机上做全量真实 RAR 分卷验证。
* **桌面外壳与打包版**：WebView2 的真实拖拽回填、多屏高 DPI 适配，以及 PyInstaller 产物的整批真实任务压测仍在持续验证。
* 本项目面向 Windows；macOS / Linux 未验证。

<details>
<summary><strong>常见问题排查（点击展开）</strong></summary>

* **双击 exe 没反应 / 窗口白屏**：确认运行的是完整 onedir 目录而不是单个 exe；确认装了 WebView2；默认端口 `8765` 被占用时先关掉已有实例，或用 `--port 8766`。
* **拖入文件夹时伪装包没被扫到**：文件夹扫描只收录能确定为压缩包的候选，请把 `.jpg` 或无后缀伪装包单独拖入窗口。
* **一直提示缺卷**：先补齐同目录分卷；类似 `.77` 这种只是改了后缀的单包，程序会先用 7z 实际打开，不要急着判缺卷。
* **明明有空间却报 `PK-1301`**：看的是**输出目录所在分区**的实时可用空间，不是系统盘；输出目录与回收站跨分区时，逻辑删除还要额外占空间。
* **解压到一半失败，输出目录会不会有残留**：不会进入改名阶段，`attempt-*` 临时目录会自动清理，已完成的成品目录保持不动。
* **密码正确但文件名仍是乱码**：先 `prekikoeru fix-encoding <目录> --dry-run` 预览，确认后再去掉 `--dry-run` 执行。
* **想换机器继续跑**：拷走整个数据目录（配置 + 密码库 + `state.db`），或在旧机 `prekikoeru migrate` 后带走产物。

</details>

---

## 开发者

<details>
<summary><strong>架构：Python 业务层 + 本机 HTTP/SSE 引擎 + React 前端 + pywebview 外壳</strong></summary>

```text
web/src (React)  ──HTTP/SSE──>  engine (FastAPI/uvicorn, 127.0.0.1)
                                    │
                                    ▼
                              app/ 业务层（流水线、调度、改名）
                                    │
        ┌───────────────────────────┼───────────────────────────┐
        ▼                           ▼                           ▼
  infra/sevenzip             infra/dlsite                infra/sqlite
  （7z 适配/分卷/隐写）       （元数据/缓存/图标）          （state.db 去重）
```

* 桌面外壳只是「起引擎 + 开一个 WebView 指向本机地址」，所以浏览器里也能直接打开调试。
* 业务层不依赖界面，CLI 与 Web 走同一套 `Runtime` / `Pipeline`。
* 前端是 V2.1 独立副本（`web/`），构建产物是单文件 `web/dist/index.html`。

</details>

<details>
<summary><strong>构建与测试</strong></summary>

```powershell
# 全量测试（当前 440+ 项，含真实 7z 冒烟）
$env:PYTHONPATH = "src"
.venv\Scripts\python -m pytest -q

# 前端构建（Vite 单文件产物）
cd web
npm install
npm run build
```

* 真实 7z / 并发矩阵 / UI 冒烟脚本：`scripts/real_7z_matrix.py`、`scripts/v21_real_matrix.py`、`scripts/v21_ui_smoke.py`。
* 打包：`packaging/build_web.ps1`（PyInstaller onedir）+ `packaging/build_installer.ps1`（安装器与便携包）。
* CI：`.github/workflows/ci.yml` —— push / PR 时跑 `pytest` + `tsc` + `vite build`。
* 发版：推 `vX.Y.Z` 标签触发 `.github/workflows/release.yml`，自动构建并上传 `setup.exe` / `portable.zip` / `SHA256SUMS.txt` 到 Release。

</details>

<details>
<summary><strong>项目结构</strong></summary>

| 路径 | 内容 |
| --- | --- |
| `src/prekikoeru/core/` | 纯领域层：配置、分卷与改名分卷识别、乱码修复、密码候选、前后置过滤、路径原子占用 |
| `src/prekikoeru/app/` | 流水线、任务管理、调度、诊断（业务编排层） |
| `src/prekikoeru/infra/` | 7-Zip 适配、写盘速度采样、DLsite 元数据、SQLite 状态库 |
| `src/prekikoeru/engine/` | 本机 HTTP + SSE 引擎与 DTO 序列化 |
| `src/prekikoeru/ui_web/` | pywebview 桌面外壳入口 |
| `src/prekikoeru/cli.py` | 命令行入口（与界面共用业务层） |
| `web/` | React 19 + Vite 前端（单文件构建） |
| `packaging/` | PyInstaller spec / 构建脚本 / 安装与卸载器源码 |
| `docs/` | 架构、引擎 API、排障、升级记录与界面预览图 |
| `tests/` | pytest 全量测试（含真实 7z 冒烟） |

</details>

---

## 致谢与许可

感谢 **DLsite Rename** 提供的命名与元数据整理思路、**Kikoeru** 提供的本地音声库生态参考，以及 **7-Zip、pywebview、FastAPI、React、Vite** 等开源项目。

本项目采用 [MIT License](LICENSE) 发布。仅供个人合法备份与本地媒体库整理使用，与 DLsite、Kikoeru 官方无任何关联。
