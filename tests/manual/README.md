# v2 手工 QA / 真机验证脚本

这些脚本是 2026-11-04 → 11-05 对 v2 做对照测试与真机验证时留下的探针，原在根目录 `tmp_qa_v2/`，整理后迁到这里。
它们不是 pytest 套件的一部分，**默认不会被 `pytest -q` 收集**（文件名不以 `test_` 开头）。

## 用途

脚本按「正确行为」写断言，所以早期版本里出现的 `FAIL` 往往是**复现了当时的 bug**，不是测试框架坏了。
修复后的回归结果见：

- [`../../docs/FIXES-2026-11-04-p0.md`](../../docs/FIXES-2026-11-04-p0.md)
- [`../../docs/FIXES-2026-11-04-p1.md`](../../docs/FIXES-2026-11-04-p1.md)
- [`../../docs/FIXES-2026-11-04-p2.md`](../../docs/FIXES-2026-11-04-p2.md)
- [`../../docs/VERIFICATION-2026-11-05.md`](../../docs/VERIFICATION-2026-11-05.md)

## 环境

```powershell
cd H:\dsh_workspace\prekikoeru-next-v2
$env:PYTHONPATH = "src"
$py = "..\_progtest\qtvenv2\Scripts\python.exe"
```

- 7z 子进程、Chrome 自动化、打包相关脚本需要 `danger-full-access`；默认沙箱会 `WinError 5` / 管道失败。
- 浏览器脚本使用 Chrome + Selenium，Chrome/chromedriver 路径与端口见各脚本顶部；chromedriver 在工作区 [`../../../tools/chromedriver/`](../../../tools/chromedriver/)。
- 所有测试数据写在 `tests/manual/run/`、`tests/manual/chromeprof*/`，可随时删除，不影响源码。

## 脚本分组

| 脚本 | 用途 |
| --- | --- |
| `qa_e2e.py` / `qa_volumes.py` | 真实 7z：普通 ZIP 全链路、真实分卷归并 |
| `qa_encrypted.py` / `qa_longpath.py` / `qa_stego.py` | 加密 ZIP/7z、>260 字符长路径、mp4/mkv 隐写包 |
| `qa_folder.py` / `qa_nested.py` / `qa_orphan.py` | 添加文件夹展开、嵌套包回收站、父任务删除后的子任务 |
| `qa_restart.py` / `qa_backend.py` / `qa_dead_settings.py` | 设置校验/重启、后端 API、失效设置项 |
| `qa_cancel_retry.py` / `qa_autopause_service.py` | 取消后重试、批次结束自动暂停 |
| `qa_ui.py` / `qa_ui_more.py` / `qa_ui_tags.py` / `qa_drawer.py` | Web UI：顶栏、恢复/丢弃、标签顺序、抽屉请求 |
| `qa_p1_ui.py` / `qa_p2_ui.py` | P1/P2 修复后的 UI 回归 |
| `check_icon.ps1` | 打包产物图标检查（PowerShell） |

## 跑单个脚本

```powershell
cd H:\dsh_workspace\prekikoeru-next-v2
$env:PYTHONPATH = "src"
..\_progtest\qtvenv2\Scripts\python.exe tests\manual\qa_e2e.py
```

浏览器类脚本会自己起引擎/页面，按脚本内打印的步骤操作；Chrome 版本不匹配时先换 `tools/chromedriver`。
