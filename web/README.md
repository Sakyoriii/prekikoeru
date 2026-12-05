# prekikoeru Web 前端

PySide6 界面的替代品：Vite + React 19 + TypeScript，产物是**单个 HTML 文件**（JS/CSS 全内联），
既能被 pywebview 加载，也能开发时直接用浏览器打开。

- 上层文档：[`../prekikoeru-next-v2/PROGRESS.md`](../prekikoeru-next-v2/PROGRESS.md) ·
  [`docs/ENGINE-API.md`](../prekikoeru-next-v2/docs/ENGINE-API.md)
- 设计来源：队列页原型（树形行 + 整行进度填充 + 右侧详情抽屉）

## 开发

```powershell
cd web
npm install                 # 需要联网；沙箱下会 spawn EPERM，用 danger-full-access
node node_modules/vite/bin/vite.js build
```

构建必须用自带 Node 24（系统 v16 只够跑 npm 安装）：

```
H:\DSH\DSH NEXT\resources\runtime\x64\primary-runtime\dependencies\node\bin\node.exe
```

产物：`dist/index.html`（约 311 KB / gzip 97 KB），可直接 `file://` 打开；由引擎 `/` 同源提供时用真实 API + SSE。

## 当前状态

- ✅ 视觉与交互完成（队列、抽屉、设置六页、密码库、临时密码、补密码）
- ✅ 已接引擎：`api.ts` + `engine.ts`（snapshot + SSE），无 token/连不上时退回 `data.ts` 演示数据
- ✅ 任务/设置/密码/暂停/取消/重试全部走 HTTP；真实 7z 与 DLsite 改名在桌面冒烟中通过

## 目录

```
src/
  App.tsx                 状态、假进度、模态编排
  types.ts                任务/设置类型 + DEFAULT_SETTINGS（取自 core/config.py）
  lib.ts                  状态表、格式化、体积加权 rollup、计数
  data.ts                 28 条演示任务
  styles.css              全部样式（从原型抽取）
  components/             TopBar / FilterBar / Queue / Drawer / Modal
  components/modals/      SettingsModal / PasswordLibrary / TempPasswords / PasswordPrompt
```
