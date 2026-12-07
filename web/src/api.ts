/**
 * 引擎 HTTP 客户端。
 *
 * 所有对后端的调用都收敛在这个文件里：将来要换回 pywebview bridge，
 * 只改这里，组件层不动。
 *
 * 注意：这里返回的是后端 DTO（驼峰、progress 是 0–100），
 * 和界面用的 Task 形状不同，映射放在 phase 7 的 adapter 里做。
 */

export const ENGINE_PORT = 8765;

export type TaskState =
  | 'queued'
  | 'probing'
  | 'extracting'
  | 'needs_password'
  | 'unnesting'
  | 'scanning'
  | 'insert_rj'
  | 'filtering'
  | 'renaming'
  | 'needs_attention'
  | 'interrupted'
  | 'done'
  | 'skipped'
  | 'failed'
  | 'cancelled';

export interface TaskErrorDto {
  code: string;
  message: string;
  stage: string | null;
  detail: string | null;
}

export interface TaskDto {
  id: string;
  parentId: string | null;
  name: string;
  rj: string | null;
  rjOverride: string | null;
  rjCandidates: string[];
  hasRj: boolean;
  state: TaskState;
  stage: string | null;
  progress: number;
  currentFile: string | null;
  speedBps: number;
  source: string;
  outputRoot: string | null;
  sizeBytes: number;
  volumeCount: number | null;
  isSplit: boolean;
  encrypted: boolean;
  attempts: number;
  startedAt: string | null;
  finishedAt: string | null;
  elapsedMs: number;
  error: TaskErrorDto | null;
  operations: Array<Record<string, unknown>>;
  createdAt: string | null;
  updatedAt: string | null;
}

export interface ArchiveEntryDto {
  path: string;
  size: number;
  isDir: boolean;
  encrypted: boolean;
}

export interface TaskDetailDto extends TaskDto {
  archive: {
    format: string | null;
    totalSize: number;
    volumeCount: number | null;
    isSplit: boolean;
    solid: boolean;
    encrypted: boolean;
    entries: ArchiveEntryDto[];
    truncated: boolean;
  } | null;
  password: { used: boolean; secret: string; attempts: number };
  outputs: Array<{ path: string; size: number; isDir: boolean }>;
}

export interface SessionDto {
  id: string;
  state: 'idle' | 'running' | 'paused';
  startedAt: string;
  /** 按过「开始」之后、队列在动且没暂停的秒数。 */
  elapsedSec: number;
  lastSeq: number;
  /** V2.1：任务 worker 数 / 当前 7z 数 / 全局上限 */
  concurrency?: { workers: number; active7z: number; limit7z: number };
}

export interface CountsDto {
  total: number;
  done: number;
  failed: number;
  needsPassword: number;
  needsAttention: number;
  running: number;
  queued: number;
  skipped: number;
}

export interface PasswordEntryDto {
  id: string;
  secret: string;
  created_at: string;
  hits: number;
  last_hit_at: string | null;
  tags: string[];
  note: string;
  enabled: boolean;
}

export interface SnapshotDto {
  seq: number;
  session: SessionDto;
  counts: CountsDto;
  tasks: TaskDto[];
  settings: Record<string, unknown>;
  output: string;
}

/** 设置页「关于」的只读运行信息；版本号来自后端包版本。 */
export interface AboutDto {
  name: string;
  version: string;
  python: string;
  platform: string;
  dataDir: string | null;
  configPath: string | null;
  sevenZip: {
    path: string | null;
    version: string | null;
  };
}

export interface EngineEventDto {
  seq: number;
  type: string;
  at: string;
  data: Record<string, any>;
}

let token = '';
// 页面由引擎自己发（http://127.0.0.1:<port>）时就同源，别写死 8765；
// 只有本地 file:// 打开（没有 origin）才回落到默认端口。
let origin =
  typeof location !== 'undefined' && location.protocol.startsWith('http')
    ? location.origin
    : `http://127.0.0.1:${ENGINE_PORT}`;

/** 外壳启动时调用：从窗口 URL 的 ?t= 读 token，或直接注入。 */
export function configure(opts: { token?: string; origin?: string }): void {
  if (opts.token) token = opts.token;
  if (opts.origin) origin = opts.origin;
}

export function currentToken(): string {
  return token;
}

function headers(extra: Record<string, string> = {}): Record<string, string> {
  return { 'X-PK-Token': token, 'Content-Type': 'application/json', ...extra };
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const resp = await fetch(origin + path, {
    ...init,
    headers: headers(init.headers as Record<string, string> | undefined),
  });
  if (!resp.ok) {
    let detail = resp.statusText;
    try {
      const body = await resp.json();
      detail = body.detail ?? detail;
    } catch {
      /* 后端没给 JSON 就用状态文本 */
    }
    throw new EngineError(resp.status, String(detail));
  }
  if (resp.status === 204) return undefined as T;
  return (await resp.json()) as T;
}

export class EngineError extends Error {
  constructor(public status: number, message: string) {
    super(message);
    this.name = 'EngineError';
  }
}

export const api = {
  snapshot: () => request<SnapshotDto>('/api/snapshot'),

  taskDetail: (id: string) => request<TaskDetailDto>(`/api/tasks/${id}`),

  logs: (limit = 200) => request<{ lines: Array<{ text: string }> }>(`/api/logs?limit=${limit}`),

  diagnostics: () =>
    request<{
      environment: string;
      logs: Array<{ text: string }>;
      counts: CountsDto;
      output: string;
    }>('/api/diagnostics'),

  about: () => request<AboutDto>('/api/about'),

  addTasks: (paths: string[], force = false) =>
    request<{ ids: string[]; skipped: string[] }>('/api/tasks', {
      method: 'POST',
      body: JSON.stringify({ paths, force }),
    }),

  taskPassword: (id: string, secret: string, remember = false) =>
    request<{ ok: boolean }>(`/api/tasks/${id}/password`, {
      method: 'POST',
      body: JSON.stringify({ secret, remember }),
    }),
  retry: (id: string) => request<{ ok: boolean }>(`/api/tasks/${id}/retry`, { method: 'POST' }),
  retryRename: (id: string, rjcode: string) =>
    request<{ task: TaskDto }>(`/api/tasks/${id}/rename`, {
      method: 'POST',
      body: JSON.stringify({ rjcode }),
    }),
  setRj: (id: string, rjcode: string) =>
    request<{ task: TaskDto }>(`/api/tasks/${id}/rj`, {
      method: 'POST',
      body: JSON.stringify({ rjcode }),
    }),
  resolveRjTitles: (rjcodes: string[]) =>
    request<{ works: Array<{ rj: string; title: string }> }>('/api/metadata/batch', {
      method: 'POST',
      body: JSON.stringify({ rjcodes }),
    }),
  skip: (id: string) => request<{ ok: boolean }>(`/api/tasks/${id}/skip`, { method: 'POST' }),
  cancel: (id: string) => request<{ ok: boolean }>(`/api/tasks/${id}/cancel`, { method: 'POST' }),
  remove: (id: string) => request<{ removed: number }>(`/api/tasks/${id}`, { method: 'DELETE' }),
  clearTasks: () => request<{ removed: number }>('/api/tasks/clear', { method: 'POST' }),
  reveal: (taskId: string) =>
    request<{ path: string }>('/api/reveal', { method: 'POST', body: JSON.stringify({ taskId }) }),
  revealTarget: (target: 'output' | 'recycle') =>
    request<{ path: string }>('/api/reveal', { method: 'POST', body: JSON.stringify({ target }) }),

  start: () => request<SessionDto>('/api/session/start', { method: 'POST' }),
  pause: () => request<SessionDto>('/api/session/pause', { method: 'POST' }),
  resume: () => request<SessionDto>('/api/session/resume', { method: 'POST' }),
  retryAll: () =>
    request<{ requeued: string[]; session: SessionDto }>('/api/session/retry-all', {
      method: 'POST',
    }),

  saveSettings: (values: Record<string, unknown>) =>
    request<{ settings: Record<string, unknown>; warnings?: string[] }>('/api/settings', {
      method: 'PUT',
      body: JSON.stringify({ values }),
    }),
  validateSettings: (values: Record<string, unknown>) =>
    request<{ errors: string[]; warnings?: string[] }>('/api/settings/validate', {
      method: 'POST',
      body: JSON.stringify({ values }),
    }),
  exportSettings: (values: Record<string, unknown>) =>
    request<{ text: string }>('/api/settings/export', {
      method: 'POST',
      body: JSON.stringify({ values }),
    }),
  importSettings: (text: string) =>
    request<{ settings: Record<string, unknown> }>('/api/settings/import', {
      method: 'POST',
      body: JSON.stringify({ text }),
    }),

  passwords: () => request<{ library: PasswordEntryDto[]; temp: string[] }>('/api/passwords'),
  addPassword: (secret: string, note = '', enabled = true) =>
    request<PasswordEntryDto>('/api/passwords', {
      method: 'POST',
      body: JSON.stringify({ secret, note, enabled }),
    }),
  removePassword: (ident: string) =>
    request<{ removed: boolean }>(`/api/passwords/${encodeURIComponent(ident)}`, { method: 'DELETE' }),
  updatePassword: (ident: string, patch: { secret?: string; note?: string }) =>
    request<PasswordEntryDto>(`/api/passwords/${encodeURIComponent(ident)}`, {
      method: 'PUT',
      body: JSON.stringify(patch),
    }),
  applyPasswords: (secrets: string[]) =>
    request<{ temp: string[]; requeued: string[] }>('/api/passwords/apply', {
      method: 'POST',
      body: JSON.stringify({ secrets }),
    }),
  clearTempPasswords: () => request<{ ok: boolean }>('/api/passwords/temp/clear', { method: 'POST' }),

  /**
   * 订阅事件流。返回取消函数。
   * EventSource 不能带请求头，所以 token 走 query。
   */
  events(onEvent: (event: EngineEventDto) => void, after = 0): () => void {
    const source = new EventSource(`${origin}/api/events?t=${encodeURIComponent(token)}&after=${after}`);
    const types = [
      'snapshot',
      'session',
      'task.added',
      'task.updated',
      'task.progress',
      'task.removed',
      'tasks.cleared',
      'batch.done',
      'password.required',
      'settings.changed',
      'log',
      'engine.error',
    ];
    const handler = (type: string) => (raw: MessageEvent) => {
      try {
        onEvent(JSON.parse(raw.data) as EngineEventDto);
      } catch {
        /* 半截包直接丢，SSE 会补 */
      }
      void type;
    };
    types.forEach((type) => source.addEventListener(type, handler(type) as EventListener));
    return () => source.close();
  },
};
