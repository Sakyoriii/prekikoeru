# 引擎 API（HTTP + SSE）

> 状态：**只读、写操作、`ui_web` 外壳均已实现（2026-11-04）**；本文按当前代码更新。
> 目标：把 `runtime` 暴露成一个本机 HTTP 服务，Web 界面（`web/`）通过它拿数据、发命令、收事件。
> 决策：**HTTP + SSE，默认端口 8765**，`--port` 可临时改。

## 1. 为什么是 HTTP + SSE

对比过 pywebview 的 JS bridge：bridge 只解决「JS → Python 调用」，反方向没有推送通道，只能用
`window.evaluate_js("...")` 拼字符串，**是同步阻塞的** —— 解压线程每推一条进度就会被 webview
执行一次 JS 求值，100 条/秒会直接拖慢界面。

SSE 是浏览器原生的单向流（`EventSource`），服务端只管往连接里写，不阻塞工作线程，断线自动重连。
代价只是开一个本机端口 + 一个 token。

**这不是单向门**：前端所有调用都收敛在 `web/src/api.ts` 的 8 个函数里，将来要换回 bridge 只改这一个文件。

## 2. 进程与端口

```
┌──────────────────────────────────────────────┐
│ prekikoeru.exe                                │
│                                               │
│  main thread ── pywebview window ── WebView2  │
│       │                            (web/dist) │
│       │                                       │
│  serve thread ── uvicorn.Server ── :8765 ─────┼── HTTP / SSE
│       │                                       │
│  worker threads ── TaskManager / Pipeline     │
│       └──── EventBus（线程安全）──▶ SSE 广播   │
└──────────────────────────────────────────────┘
```

- 只绑 `127.0.0.1:8765`，**不监听外网**。
- 端口固定：占用了就直接报错退出，提示「端口 8765 被占用（可能已有一个实例在跑）」。
  `--port` 可临时改，用于调试；界面里不暴露。
- 窗口加载 `http://127.0.0.1:8765/?t=<token>`，不走 `file://`。

## 3. 鉴权

- 每次启动生成 `secrets.token_urlsafe(24)`（`secrets.compare_digest` 常量时间比对）。
- 所有请求带 `X-PK-Token: <token>`，不匹配一律 401；全部响应附带 `Referrer-Policy: no-referrer`。
- CORS 仅放行本机回环（`127.0.0.1` / `localhost`）与本地 `file://`（`Origin: null`），拦截外部网页跨域访问。
- 前端首次从 `?t=<token>` 取到 token 后存入 `sessionStorage` 并用 `history.replaceState` 擦除地址栏参数，既避免外链泄露，又保证 F5 刷新保持 live 模式。
- SSE 用 `?t=<token>`（EventSource 不能设自定义 header），校验后同样放行。
- 静态资源（`/`、`/assets/*`）不校验 token，但页面里的 API 调用需要 —— 防止同机其它程序直接操作你的队列。
- 不做 HTTPS：本机回环，没必要。

## 4. 端点

约定：请求/响应均为 `application/json`；错误体 `{"error": {"code": "PK-1102", "message": "..."}}`。

### 4.1 读取

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | `{ok, version, uptime, pid, frozen}`；免 token |
| GET | `/api/snapshot` | 全量快照：`{seq, tasks[], counts, settings, session}`；`session.concurrency = {workers, active7z, limit7z}`（V2.1） |
| GET | `/api/tasks/{id}` | 详情：`archive`（条目/总量/加密）、`password`（`{used, secret, attempts}`，明文不遮罩）、`operations`、`outputs`；`operations` 里 `op=classify` 记录 `parallelism/parallel/internalThreads/entries/avgMb/thresholdMb/minEntries/note` |
| GET | `/api/settings` | 当前配置（`settings_dict` 扁平结构） |
| GET | `/api/passwords` | `{library:[{id,password,note,hits,last_hit_at,enabled}], temp:[...]}`，明文 |
| GET | `/api/logs?limit=200` | 引擎内存 ring 日志（状态/设置/批次），`limit` 1–2000 |
| GET | `/api/diagnostics` | `{environment, logs, counts, output, scheduler}`，给诊断弹窗 |
| GET | `/api/about` | `{name, version, python, platform, dataDir, configPath, sevenZip:{path,version}}`，给设置页「关于」；版本取自 `prekikoeru.__version__` |
| GET | `/api/events?after=<seq>` | SSE；也读 `Last-Event-ID` 头，见 §5 |

### 4.2 写入

| 方法 | 路径 | 体 | 说明 |
|---|---|---|---|
| POST | `/api/tasks` | `{paths:[str], force?:bool}` | 展开目录、只提交分卷首卷；返回 `{ids, skipped}` |
| POST | `/api/tasks/{id}/password` | `{secret, remember?}` | 给单任务补密码并重试 |
| POST | `/api/tasks/{id}/retry` | — | 重试；点已完成父包重试时自动级联重试其下所有未完成/失败子包（保留 `merge_into`），不重复解压父包 |
| POST | `/api/tasks/{id}/rename` | `{rjcode}` | 缺 RJ（PK-2003）时补号，只重跑改名，不解压；返回 `{task}` |
| POST | `/api/tasks/{id}/rj` | `{rjcode}` | 任意状态提前补 RJ；排队/运行中只记覆盖值，待补状态立刻改名；返回 `{task}` |
| POST | `/api/metadata/batch` | `{rjcodes:[str]}` | 批量解析候选作品名（DLsite 缓存）；返回 `{works:[{rj,title}]}` |
| POST | `/api/tasks/{id}/skip` | — | 跳过 |
| POST | `/api/tasks/{id}/cancel` | — | 取消（运行中终止 7z） |
| DELETE | `/api/tasks/{id}` | — | 从列表移除（运行中会先取消） |
| POST | `/api/tasks/clear` | `{allTasks?:bool}` | 清空；默认只清结束项（关窗内部调用保留 `NEEDS_PASSWORD / NEEDS_ATTENTION / INTERRUPTED` 及父链） |
| POST | `/api/reveal` | `{taskId}` 或 `{target:"output"\|"recycle"}` | 打开任务输出目录 / 输出根 / 回收站；回收站不存在会自动建目录 |
| POST | `/api/session/start` `/pause` `/resume` `/retry-all` | — | 开始/柔和暂停/继续/一键全部重启（全终止时重排失败、中断、取消、手动跳过与待密码任务，返回 `{requeued, session}`） |
| PUT | `/api/settings` | `{values}` | 增量补丁；整批校验后落盘，返回 `{settings, warnings}`（警告不阻塞保存） |
| POST | `/api/settings/validate` | `{values}` | 只校验，返回 `{errors, warnings}` |
| POST | `/api/settings/export` `/import` | `{values}` / `{text}` | YAML 导出/解析（也兼容 JSON） |
| POST | `/api/passwords` | `{secret,note?,enabled?}` | 新增库条目 |
| PUT | `/api/passwords/{id或secret}` | `{secret?,note?}` | 修改 |
| DELETE | `/api/passwords/{id或secret}` | — | 删除 |
| POST | `/api/passwords/apply` | `{secrets}` | **整批覆盖**临时密码并重排队 |
| POST | `/api/passwords/temp/clear` | — | 清空临时密码 |

> 密码库条目现在有 `id`（`PasswordLibrary` 生成）；`{ident}` 也接受原密码字符串，兼容旧前端。
>
> **缺 RJ（PK-2003）**：DLsite 查不到作品不再算任务失败；解压结果保留、子包继续提交，任务进入
> `needs_attention`。`POST /api/tasks/{id}/rename` 只重跑改名（复用已解压目录），RJ 格式严格为
> `[RBV]J\d{6,8}`（大小写不敏感）。
>
> `task_dict` 增加 `hasRj` / `rjOverride` / `rjCandidates`：`hasRj=false` 且任务在排队/运行时，
> 前端可直接「提前补 RJ」；`rename` 阶段内层包出现多个 RJ 时，`rjCandidates` 列出候选。
> `sizeBytes` 在任务排队尚未探测前即按磁盘全部分卷总字节数返回（并持久化 `source_size`），探测后切为归档内总量。
> `session.state` 区分手动暂停与批次完成自动暂停：队列全终止（0 在途、0 排队）时一律回到 `idle`；`remove` / `clear_tasks` 后同步广播 `session`。
> 设置保存成功后同步 `pipeline.output_root` 并重建 `DlsiteClient`（proxy/timeout 热应用）。
> `warnings` 目前有两类：`deletion.mode=recycle` 且回收站与输出目录**不在同一卷**时提醒——同卷删除只是
> rename（几乎不读写数据），跨卷会退化成「复制 + 删除」，每个包整份读写一遍，明显拖慢解压；
> V2.1 保存 `taskWorkers` / `globalLimit` / 门名额后，如果和当前运行实例不同，会提醒「重启后生效」。
> 前端把它当**保存前二次确认**：先 `POST /settings/validate`，有 warnings 就在设置页内联出「返回修改 / 仍然保存」，
> 确认后才 `PUT /settings`（不阻塞接口本身，接口仍会照常保存并回传 warnings）。
> 默认过滤规则来自老版 prekikoeru 的 `filter.keyword`（含两条老版里被注释的规则，`enabled=false`），并额外带上 macOS 元数据规则（`__MACOSX`、`.DS_Store`、`._*`，默认启用）。
>
> **V2.1 新增设置字段**（驼峰，与 `settings_dict` 一致）：
>
> | 字段 | 类型 / 范围 | 默认 | 说明 |
> | --- | --- | --- | --- |
> | `taskWorkers` | int 1–8 | 2 | 顶层任务 worker 数 N；重启生效 |
> | `globalLimit` | int 1–16 | 6 | 全局 7z 上限 M；重启生效 |
> | `classification` | bool | true | 按包结构分 MT/ST/IO |
> | `mtExclusive` | bool | true | MT 独占解压门 |
> | `stParallel` | int 1–6 | 6 | ST-non-solid 的 P 上限；公平预设 3，小文件仍 1 |
> | `ioParallel` | int 1–6 | 6 | IO 的 P 上限；公平预设 3，HDD 预设 1 |
> | `mmtMt` | `"default"` 或 `"1"`–`"16"` | `"default"` | MT 的 `-mmt` |
> | `mmtSt` | `"default"` 或 `"1"`–`"16"` | `"default"` | ST/IO 的 `-mmt`；保守预设 `"1"` |
> | `parallelEncrypted` | bool | true | 加密包密码校验通过后也按条目并行 |
> | `avgFileMb` | float 0–1000000 | 4 | 条目并行触发：条目数 ≥ 4 且平均条目 ≥ 该值（MB）；`1000000` = 总开关关闭 |
> | `ratio` / `forceParallelMb` | — | — | **已废弃**，仅兼容旧客户端，不再参与决策 |
> | `separateForeignInner` | bool | false | 内层包 RJ 与父作品不同时单独建子目录；默认拍平 |
>
> 校验：`taskWorkers > 1` 时 `globalLimit >= taskWorkers`。旧字段 `ioShared` 仍可作为 `ioParallel` 的别名写入；读取 `/api/settings` 时只返回 `ioParallel`。
> 并行总开关不在后端：前端关闭时写 `avgFileMb = 1000000`（`PARALLEL_OFF_MB`），后端按“条目数 ≥ 4 且平均 ≥ 阈值”判定为恒串行。

### 4.3 不该走 HTTP 的两件事

- **拖拽文件**：WebView2 的 `dragDrop` 事件里拿到的路径，走 `pywebview` 的 `window.dom` 或 `pywebviewFullPath`；
  也可以走 HTTP（`POST /api/tasks`），但拿路径这一步必须在前端完成。
- **打开文件选择框**：`pywebview.window.create_file_dialog()`，不要用 `<input type=file>` ——
  后者在 WebView 里拿到的是内存中的 File 对象，不是本地路径。

## 5. 事件流

`GET /api/events` 返回 `text/event-stream`；每条事件统一是 `{seq,type,at,data}`，`data` 里放负载：

```
id: 1042
event: task.progress
data: {"seq":1042,"type":"task.progress","at":"2026-11-04T01:50:12.331+08:00","data":{"task":{"id":"RJ01073321","parentId":null,"state":"extracting","stage":"extract","progress":62.0,"speedBps":386000000,"currentFile":"disc2/bonus.zip",...}}}

id: 1043
event: task.updated
data: {"seq":1043,"type":"task.updated","at":"...","data":{"task":{"id":"RJ01055577","state":"failed","error":{"code":"PK-1101","message":"CRC 校验失败","detail":"分卷 2"},...},"reason":"failed"}}
```

### 5.1 事件类型

| type | 触发 | `data` 关键字段 |
|---|---|---|
| `snapshot` | 连接建立/慢消费者重连 | `tasks[]`, `counts`, `settings`, `session`, `seq` |
| `session` | 开始/暂停/继续/全部重启/批次结束/移除或清空任务 | `session`（`state/elapsedSec/concurrency`） |
| `task.added` | 新任务入队（含子包） | `task`（完整对象） |
| `task.updated` | 状态/阶段/错误变化 | `task`、`reason`（TaskEvent kind） |
| `task.progress` | 进度/速度 | `task`（10 Hz 节流） |
| `task.removed` | 从列表移除 | `taskId` |
| `tasks.cleared` | 清空列表 | `removed` |
| `batch.done` | 队列跑空、自动暂停 | `counts` |
| `password.required` | 进入 `NEEDS_PASSWORD` | `task`（不含密码） |
| `settings.changed` | 设置保存成功 | `settings`（完整扁平对象） |

**密码永远不进事件流**；`task_dict` 不返回 `password`，只有 `/api/tasks/{id}` 详情会带实际密码（`password.secret`，明文、不遮罩，本机 token 保护）。

### 5.2 节流与合并

- 服务端对 `task.progress` 做 **10 Hz 节流**（与 Qt 版 `EventBridge` 的节流一致），同一任务仅保留最新值。
- `task.updated` / `task.added` / `password.required` **不节流、不丢弃**。
- 每个 SSE 订阅者一个 `queue.Queue(maxsize=512)`；满了优先丢 `task.progress`，控制类事件阻塞等待 100ms 后仍满则断开该连接（让浏览器重连 + 拉快照）。

### 5.3 断线重连

分两种情况，处理方式不同：

**同一页面内的瞬时断开**（进程还活着，网络/渲染短暂问题）
- 浏览器 `EventSource` 自动重连，带 `Last-Event-ID`。
- 服务端保留最近 **500 条**事件环形缓冲；命中则补发 `seq > Last-Event-ID` 的增量。

**用户刷新页面（F5）**
- 新页面没有 `Last-Event-ID`，也不需要补发：直接 `GET /api/snapshot` 拿当前状态即可。
- 因为引擎进程还活着，**任何"历史"都能按需重新拉取**（日志走 `GET /api/logs`），快照不必背历史。

**引擎进程崩了**
- 窗口和白板一起没了，补发快照没有意义；外壳检测到心跳失败就直接提示"引擎已退出"并允许重启。
- 重启后任务状态从 `state.db` 恢复（`INTERRUPTED` 流程），和历史缓存无关。

### 5.4 前端消费方式

```ts
const es = new EventSource(`/api/events?t=${token}&after=${snapshot.seq}`);
es.addEventListener('task.progress', (e) => applyEvent(JSON.parse(e.data)));
```

React 侧不用全局状态库：`useReducer` + 事件 reducer 即可，快照事件直接替换 state。

## 6. 线程与生命周期

- `uvicorn.Server` 跑在专用线程，`server.run()` 阻塞；启动前先 `await` 端口绑定成功，再开窗口。
- 退出顺序：窗口 `closing` → `server.should_exit = True` → join（最多 3s）→ 关闭 SSE 连接 → 停 TaskManager（现有逻辑）。
- EventBus 是现有的 `TaskEvent` 回调的再包装：`Runtime` 里已有 `pipeline.on_event` / `task_manager.on_event`，SSE 作为订阅者工作，CLI 完全不受影响（Qt 界面已于 2026-12-05 移除）。

## 7. 与现有代码的关系

```
新增：
  src/prekikoeru/engine/api.py      FastAPI app（或标准库 http.server + 手写 SSE，见 §8）
  src/prekikoeru/engine/events.py   EventBus + 环形缓冲
  src/prekikoeru/engine/server.py   uvicorn 线程管理与端口绑定
  src/prekikoeru/ui_web/app.py      pywebview 窗口 + 端口 + token
改动：
  core/tasks.py                     暴露 to_dict()（快照序列化）
  app/runtime.py                    暴露 subscribe()/unsubscribe()
  pyproject.toml                    可选依赖 [web]: fastapi, uvicorn, pywebview
不改：
  core/ infra/ app/stages/ 任何业务逻辑
```

## 8. 依赖选择

- **FastAPI + uvicorn**：写起来快，SSE 用 `StreamingResponse` 即可；体积 +6MB 左右（打进 exe 后）。
- **标准库 `http.server` + `ThreadingHTTPServer`**：零依赖，但路由/JSON 校验/SSE 全要手写，约 400 行，且并发连接要自己管。
- **已定 FastAPI**（2026-11-04）；接口不变的话，将来体积敏感还能降级到标准库版本。

## 9. 验证清单（实现完必须逐条过）

1. 端口被占用时：进程启动失败，弹窗说明，不留半启动状态。
2. token 错误：所有 `/api/*` 返回 401，SSE 立刻关闭。
3. 页面刷新：10s 内重新连上，队列状态与刷新前一致（走 `Last-Event-ID` 补发）。
4. 6 个并行任务跑满：界面进度不跳、不卡；CPU 占用不超过 Qt 版的 1.5 倍。
5. 关窗口：uvicorn 线程 3s 内退出，7z 子进程被回收，无残留进程。
6. 拖入 10 个包：`POST /api/tasks/add` 一次调用，服务端返回新建的任务 id 列表。
7. 断网/断 IPC 模拟（kill 掉 SSE 连接）：前端 3s 内重连，事件不重复（按 `seq` 去重）。

## 10. 未决

- 端口固定 8765：要不要支持「已有一个实例在跑就唤起它」？现在选择报错退出。
- ~~快照里要不要带 `events` / `logs` 历史~~ → **不带**（2026-11-04 定）：后端活着就能重拉，后端死了快照无意义。快照只表示当前状态。
- 多窗口（同机开两个）目前不支持，第二个实例会因端口占用退出。

## 11. 实现状态（2026-11-04）

已落地的文件（`src/prekikoeru/engine/`）：

| 文件 | 内容 |
| --- | --- |
| `events.py` | `Event`（seq/type/at/data，`to_sse()`）、`EventBus`（容量 500、订阅者队列 512、进度可丢、控制事件挤队首） |
| `serialize.py` | `task_dict`（驼峰：id/parentId/name/rj/state/stage/progress/currentFile/speedBps/sizeBytes/error/operations/...）、`counts_of`（父 + 子 rollup）、`settings_dict`（扁平配置） |
| `service.py` | `EngineService`：接管 `manager.on_event`（保留原回调并转调）、`task.progress` 10Hz/任务节流、`snapshot/health/logs/diagnostics/session` |
| `api.py` | `create_app(service, token)`：health/snapshot/tasks/settings/passwords/logs/diagnostics/events；SSE `after=` + `Last-Event-ID` + 15s 心跳 |
| `server.py` | `EngineServer.start()/stop()`、`EnginePortInUse`、`python -m prekikoeru.engine.server --port 8765` |

已通过集成测试（`tests/test_engine_api.py` 与 `scripts/v21_ui_smoke.py`）：health 200、无 token 401、snapshot 含 settings、
SSE 依次收到 `task.added`、`task.updated`、`stop()` 后线程退出。

**当前状态**：写操作、密码库、设置校验/YAML、日志/诊断、SSE 续传/去重、`ui_web` 外壳都已接入；真实 7z、UI 回归和打包 smoke 通过（详见 P1/P2 记录）。

## 12. 写操作（Phase 6b-2，2026-11-04）

> 下表保留当时的实现记录；**当前端点以 §4 为准**（remove 是 `DELETE /api/tasks/{id}`，temp 清空是 `/api/passwords/temp/clear`，apply 是整批覆盖）。

| 端点 | 语义 | 失败 |
| --- | --- | --- |
| `POST /api/tasks` | `{paths:[str], force?:bool}` → `{ids:[str], skipped:[str]}` | 无 manager → 409 |
| `POST /api/tasks/{id}/retry` | 复用原 Task 重新入队 → `{ok}` | 状态不允许 → `{ok:false}` |
| `POST /api/tasks/{id}/skip` | 跳过（队列内即刻生效） | 同上 |
| `POST /api/tasks/{id}/cancel` | 取消（跑着的会中断） | 同上 |
| `DELETE /api/tasks/{id}` | 从未开始的队列移除 → `{removed}` | — |
| `POST /api/reveal` | `{taskId}` 打开输出目录 → `{path}` | 目录不存在 → 404 |
| `POST /api/session/pause` `/resume` | 暂停/继续，返回 session | — |
| `PUT /api/settings` | `{values}` 增量补丁 → `{settings}` | 非法值 → 400，**整批不落盘** |
| `GET /api/passwords` | `{library:[...], temp:[...]}` | — |
| `POST /api/passwords` | `{secret,note?,enabled?}` → entry | 空密码 → 400 |
| `DELETE /api/passwords/{id或secret}` | → `{removed}` | — |
| `POST /api/passwords/apply` | `{secrets}` 写临时密码并重排队 → `{temp, requeued}` | 无 manager → 409 |
| `POST /api/passwords/temp/clear` | 清空临时密码 | — |

几条约定：

- **设置是整批事务**：`apply_settings()` 先把所有字段校验完（类型、枚举、范围、正则能不能编译），
  全部通过才落值并 `save_config`。任何一项失败整批拒绝，避免界面显示和磁盘不一致。
- **保存路径**：`Runtime.config_path`（新属性）——默认 `paths.config`，`Runtime.create(config_path=...)` 传了自定义路径就跟着走。
- **密码是明文存盘的**（`passwords.yaml` + `state.db` 的临时密码），与 Qt 版一致；`GET /api/passwords` 会原样返回明文，
  任务详情 `/api/tasks/{id}` 的 `password.secret` 也是明文（抽屉直接展示，不做遮罩），
  所以这一条只允许绑 `127.0.0.1` + token 的前提下成立。

## 13. P1 增补（2026-11-04）

- `POST /api/tasks` 现在会先展开目录（`expand_inputs`），再把压缩包交给 `TaskManager`。
- `PUT /api/settings` 现在先 `validate_config` + output/recycle 可写性检查，再落盘；保存后同步 `pipeline.output_root` 并重建 DLsite transport。
- `PUT /api/passwords/{id}`：`{secret?, note?}` 更新密码库条目。
- `POST /api/passwords/apply` 现在是**整批覆盖**临时密码（与文档语义一致）。
- `GET /api/diagnostics`：`{environment, logs, counts, output}`，给 Web 诊断弹窗用。
- `GET /api/logs` 返回引擎内存 ring 日志（状态变化/设置保存/批次完成）。
- SSE 新增 `batch.done`（`counts`）；`tasks.cleared` 也加入前端监听。
- `GET /api/tasks/{id}` 的 `outputs` 字段返回输出目录文件列表（上限 300）。
- 真实 7z `-slt` 解析修复：条目按空行分隔，不再只保留最后一个文件。
- mp4/mkv 隐写包：`SevenZip.list/extract` 的 `-t#` 由 `PreparedArchive.force_type` 透传；解压阶段取 `2.zip` 流，内层包交给子任务继续解。

## 14. P2 增补（2026-11-04）

- SSE 支持 `Last-Event-ID`；前端按 `seq` 去重，snapshot/reload 会推进 `lastSeq`。
- `POST /api/settings/validate` 只校验不落盘；`/api/settings/export|import` 走扁平 YAML（也兼容 JSON）。
- 父任务 NEEDS_ATTENTION/FAILED 时不再提交子包；`counts_of` 与前端 rollup 都按父自身 + 子包取最坏。
- `filterMatch` 支持 `relative` / `name`；设置页“浏览…”和“校验”已接通。
- `GET /api/tasks/{id}` 的 `outputs` 返回输出目录列表（最多 300 项）。
