# 架构

## 分层

```
src/prekikoeru/
  core/      纯领域：config / models / passwords / postprocess / rename / scan / tasks / volume / preview
  infra/     适配器：sevenzip(CLI + 速度采样) / sqlite(state) / dlsite(httpx+cache+icon)
  app/       pipeline / task_manager / stages / runtime / diagnostics
  engine/    本机 API 层：events / api / server / serialize / service / settings
  ui_web/    pywebview 外壳：窗口 + 端口 + token + 拖拽/文件对话框
  cli.py     argparse 入口
```

`Runtime.create()` 是唯一组装根：配置 → 状态库 → 密码库/临时密码 → DLsite → 7z → Pipeline → TaskManager。
Web 外壳、CLI、引擎 API 都只从 Runtime 取依赖，不在界面里 new 适配器。

## 界面栈决策（2026-12-05 起单一桌面栈）

```
pywebview 窗口 ──▶ http://127.0.0.1:8765 ──▶ engine/api.py ──▶ Runtime ── TaskManager ── Pipeline ── 7z / DLsite / state.db
CLI (prekikoeru) ───────────────────────────────────────────▶ Runtime
```

- **已放弃并移除 PySide6 / Qt 界面层（`src/prekikoeru/ui/`）**：V2.1 起不再双栈同步维护 GUI，桌面端统一为 `pywebview + React`。
- Web 外壳：`ui_web/app.py` 启动 `EngineServer`（uvicorn 线程）→ pywebview 打开 `http://127.0.0.1:<port>/?t=token`；关窗按“清已结束/排队/在途任务（保留 `NEEDS_PASSWORD / NEEDS_ATTENTION / INTERRUPTED` 及父链上下文）→ 停 server → `Runtime.close()`”顺序退出。
- Web 前端：React 单文件 `web/dist/index.html`；`api.ts` 收敛 REST/SSE，`engine.ts` 将 `?t=` 存入 `sessionStorage` 后用 `replaceState` 擦除地址栏参数（F5 刷新保持 live），并做 snapshot + 事件增量 + `seq` 去重，`lib.ts` 做父/子 rollup。
- SSE 断线重连带 `Last-Event-ID`；服务端环形缓冲 500 条，前端同时按 `seq` 丢旧事件。

## 流水线

```
QUEUED → PROBING → EXTRACTING → UNNESTING → INSERT_RJ → FILTERING
       → SCANNING → RENAMING → DONE
任意阶段 → FAILED / CANCELLED
EXTRACTING 无密码 → NEEDS_PASSWORD（回填重跑）
RENAMING 元数据失败/冲突 → NEEDS_ATTENTION（保留原名）
进程中断 → INTERRUPTED（启动时可恢复/丢弃）
```

- 每个 Task 对应一个拖入项；嵌套包生成 child Task，通过 `on_child` 交回 TaskManager。
- **父任务 FAILED/NEEDS_ATTENTION 时终止整条链**：不调用 `on_child`，不提交子包；管理器继续下一条顶层任务。前端 rollup 同时看父自身状态，子任务 DONE 不能覆盖父错误。
- 进度按阶段权重：探测 3%、解压 3–76%（按条目字节加权，10 Hz 节流）、后续 76–100%。
- 改名后先重映射已发现的内层包路径，再提交子任务。
- 前置过滤在解压前筛条目（命中项不落盘）；去套娃在解压后、后置过滤前执行，只拍平“单目录”层级，所以 `__MACOSX`/`.DS_Store` 这类 macOS 元数据要在前置过滤里挡掉。`afterExtract` 按 `deletion.mode` 清理源包，内层包由 `afterInner` 处理（recycle 模式进回收站）。
- mp4/mkv 隐写包用 `7z -t#` + `PreparedArchive.force_type`，解压阶段取 `2.zip` 流，内层包交给子任务。
- 临时密码 `TemporaryPasswordStore` 由 Pipeline 和 TaskManager 共用同一实例（空 store 是 falsy，不能用 `or`）。

## 速度采样（v2 新增）

```
Popen(7z) ──on_spawn(pid)──▶ ProcessIoSampler
                                  │ 每 0.4s：GetProcessIoCounters(pid).WriteTransferCount
                                  │ 每 pid 记注册基线，求和后差分
                                  ▼
                        ExtractProgress.speed_bps → Task.speed_bps → 界面
```

- 多个 7z 子进程同时写盘时按 pid 求和；子进程退出前经 `on_exit`（`sampler.finish`）趁 Popen 句柄尚未释放收割终值并归入 `_retired_bytes`，保证累计写入量单调不减、短命或并行子进程退出时不掉 0。
- 非 Windows 返回 0（不报错），界面不显示速度。
- **不做剩余时间**：7z 只输出整数百分比，并行时在子进程间跳变，ETA 不可信。

## 错误码

| 码 | 含义 |
| --- | --- |
| PK-1001 | 未找到 7z |
| PK-1002 | 7z 版本/能力不足 |
| PK-1101 | 包损坏 |
| PK-1102 | 密码错误/缺失 |
| PK-1103 | 卷不完整 |
| PK-1201 | 文件/权限错误 |
| PK-1301 | 磁盘空间不足 |
| PK-2001 | DLsite 元数据获取失败 |
| PK-2002 | 重命名失败/冲突 |
| PK-0003 | 上次退出导致的中断 |

## 线程模型

- `TaskManager` 的 worker 线程执行 `Pipeline.run`；每任务一个取消 `threading.Event`；按条目并行（`_extract_parallel`）叠加局部止损事件，首错立即取消排队与在途兄弟任务并保留首个真实错误（附条目名）。
- Web 版：`EventBus.publish()` 从 worker 线程写环形缓冲并投递到每个订阅者的 `queue.Queue`；
  uvicorn 线程里逐个写 SSE；浏览器断开时丢弃订阅者。
- **UI / HTTP 线程都不做 join/wait**；暂停在任务之间生效，当前 7z 子进程不被打断。
- `save_settings` 在配置副本上校验并先写盘成功，再原子替换 `runtime.config` 及各 stage 引用；`HttpxTransport.close()` 通过在途请求引用计数延迟释放旧连接池。

## 持久化

- `state.db`：tasks / processed / temp_passwords；任务状态、地址、错误。父任务必须等整棵子包树全部 `DONE` 才记入 `processed`（子包未完成/失败时会撤掉祖先的 `processed` 记录）。
- `cache.db`：DLsite product.json，按 (workno, locale) 缓存 30 天。
- `passwords.json`：明文密码库（数组，条目有 `id`、`password`、`note`、`hits`、`last_hit_at`、`enabled`）。
- `config.yaml`：明文配置。
- 正常关窗时清理已结束/排队/在途任务，保留 `NEEDS_PASSWORD` / `NEEDS_ATTENTION` / `INTERRUPTED` 三类待处理任务（含父链上下文），下次打开界面直接恢复可操作；异常退出后启动时 `TaskStore.mark_interrupted()` 把上次未跑完的任务标为 `INTERRUPTED`。
- `TaskManager` 用 generation 令牌作废 cancel/skip/remove_queued 后仍留在队列里的旧项；队列跑空自动 pause，显式 retry 会 resume。

## Web 前端形态

- `web/` 是独立的 Vite + React 工程，构建产物**内联成单个 `dist/index.html`**（无外部资源），
  既能被 pywebview 加载，也能在开发时用浏览器直接打开。
- 前端不持有业务状态：`snapshot` 初始化 + SSE 增量更新；所有写操作走 HTTP；`engine.ts` 用 `lastSeq` 去重，`lib.ts` 做父/子 rollup。
- 没有引擎时仍可用 `web/src/data.ts` 的演示任务；`?t=<token>` 在页面由引擎自己发时同源，`file://` 才回落 8765。

详见 [ENGINE-API.md](ENGINE-API.md)。
