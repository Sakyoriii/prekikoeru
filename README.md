# prekikoeru v2.0（归档）

> **主线已迁移到 [`main`](https://github.com/Sakyoriii/prekikoeru) 分支的 V2.1**（Web 桌面端 + CLI，已移除 Qt）。
> 本分支是 V2.0 的历史快照，保留用于回溯，不再接收改动。

Kikoeru 音声库入库前处理：7z 解压 → 去套娃 → 补 RJ → 过滤 → DLsite 元数据改名 → 结果树。

- 界面：**pywebview + React**（本机 HTTP + SSE，默认端口 8765），前端在 `web/`
- 业务层：`src/prekikoeru/`，测试：`pytest -q`
- 打包：`packaging/build_web.ps1`（PyInstaller onedir）

## 从源码运行

```powershell
python -m venv .venv
.venv\Scripts\pip install -e .[web]

cd web
npm install
npm run build
cd ..

.venv\Scripts\prekikoeru-web --root .\data
```

## 与 V2.1 的差异

V2.0 没有 MT/ST/IO 分类并发、默认 2 worker / 全局 6 个 7z 上限，也没有 V2.1 的「关于」页、安装器/卸载器与若干解析修复。