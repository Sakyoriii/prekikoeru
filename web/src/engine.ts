/**
 * 把引擎状态接进界面。
 *
 * - 有 token 且能连上引擎 → live：数据全部来自 snapshot + SSE。
 * - 连不上（直接双击打开 dist/index.html）→ demo：用 data.ts 里的样例数据，
 *   行为全部走本地模拟，页面仍然可看可点。
 *
 * 这一层只做「引擎 DTO → 界面 Task」的翻译和事件合并，不碰渲染。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  api,
  configure,
  EngineError,
  type CountsDto,
  type EngineEventDto,
  type PasswordEntryDto,
  type SessionDto,
  type SnapshotDto,
  type TaskDto,
} from './api';
import { seedTasks } from './data';
import { fromPayload, toPayload } from './settingsMap';
import { SAMPLE_SETTINGS } from './types';
import type { SettingsValues, Task, TaskState } from './types';

export type Mode = 'connecting' | 'live' | 'demo';

const STATE_MAP: Record<string, TaskState> = {
  queued: 'queued',
  probing: 'running',
  extracting: 'running',
  unnesting: 'running',
  scanning: 'running',
  insert_rj: 'running',
  filtering: 'running',
  renaming: 'running',
  needs_password: 'password',
  needs_attention: 'attention',
  interrupted: 'attention',
  done: 'done',
  skipped: 'skipped',
  failed: 'failed',
  cancelled: 'skipped',
};

const STAGE_LABEL: Record<string, string> = {
  probe: '探测',
  extract: '解压',
  unnest: '去套娃',
  scan: '扫描',
  insert_rj: '补 RJ',
  filter: '过滤',
  rename: '重命名',
};

function basename(path: string): string {
  const parts = path.split(/[\\/]/);
  return parts[parts.length - 1] || path;
}

/** 名字里去掉 RJ 号、扩展名和分隔符，得到给人看的标题。 */
function titleOf(dto: TaskDto): string {
  let text = dto.name.replace(/\.(zip|7z|rar)$/i, '');
  if (dto.rj) text = text.replace(new RegExp('^' + dto.rj + '[_ .-]*', 'i'), '');
  return text || dto.name;
}

function durationOf(dto: TaskDto): string {
  // 引擎给的是「真正处理」的毫秒数：排队、等密码都不算
  const ms = dto.elapsedMs ?? 0;
  if (!ms) return '—';
  if (ms < 1000) return '<1 秒';
  const seconds = Math.max(1, Math.round(ms / 1000));
  const mm = Math.floor(seconds / 60);
  const ss = seconds % 60;
  return `${mm}:${String(ss).padStart(2, '0')}`;
}

function stageText(dto: TaskDto): string {
  if (dto.state === 'done') return '完成';
  if (dto.state === 'interrupted') return '上次中断（可恢复）';
  if (dto.state === 'skipped') {
    // 已处理过被跳过时要说清原因，否则一行「跳过」看不出为什么没跑
    return dto.error?.code === 'PK-0001' ? '已处理过' : '跳过';
  }
  if (dto.state === 'cancelled') return '跳过';
  const base = dto.stage ? STAGE_LABEL[dto.stage] ?? dto.stage : '';
  const file = dto.currentFile ? basename(dto.currentFile) : '';
  if (base && file) return `${base} · ${file}`;
  return base || file || '—';
}

export function toTask(dto: TaskDto, kids: Task[]): Task {
  return {
    id: dto.id,
    rj: dto.rj ?? '',
    title: dto.rj ? titleOf(dto) : dto.name,
    size: dto.sizeBytes / 1e9,
    state: STATE_MAP[dto.state] ?? 'queued',
    p: Math.min(100, Math.max(0, dto.progress)),
    t: durationOf(dto),
    stage: stageText(dto),
    speedMbps: (dto.speedBps ?? 0) / (1024 * 1024),
    kids,
    open: true,
    path: dto.source,
    errorCode: dto.error?.code,
    hasRj: dto.hasRj ?? true,
    rjOverride: dto.rjOverride ?? null,
    rjCandidates: dto.rjCandidates ?? [],
  };
}

/** 平坦的 DTO 列表 → 树。父在前、子在后，保持引擎给的顺序。 */
export function buildTree(dtos: TaskDto[]): Task[] {
  const byParent = new Map<string | null, TaskDto[]>();
  for (const dto of dtos) {
    const key = dto.parentId ?? null;
    const list = byParent.get(key) ?? [];
    list.push(dto);
    byParent.set(key, list);
  }
  const build = (parent: string | null): Task[] =>
    (byParent.get(parent) ?? []).map((dto) => toTask(dto, build(dto.id)));
  return build(null);
}

export interface EngineActions {
  start: () => Promise<void>;
  pause: () => Promise<void>;
  resume: () => Promise<void>;
  retryAll: () => Promise<void>;
  addPaths: (paths: string[]) => Promise<{ ids: string[]; skipped: string[] }>;
  retry: (id: string) => Promise<void>;
  /** 补 RJ 后只重跑改名；失败会抛出给调用方（输入框内联显示） */
  retryRename: (id: string, rjcode: string) => Promise<void>;
  /** 添加后随时补 RJ：排队/运行中只记下来，待补状态立刻改名 */
  setRj: (id: string, rjcode: string) => Promise<void>;
  skip: (id: string) => Promise<void>;
  cancel: (id: string) => Promise<void>;
  remove: (id: string) => Promise<void>;
  clearTasks: () => Promise<void>;
  /** 重新拉一次快照（删除/清空后用它兜底，不依赖事件到达） */
  refresh: () => Promise<void>;
  reveal: (id: string) => Promise<void>;
  /** 打开输出根目录或回收站（target 由引擎按配置解析） */
  revealTarget: (target: 'output' | 'recycle') => Promise<void>;
  taskPassword: (id: string, secret: string, remember: boolean) => Promise<void>;
  saveSettings: (values: SettingsValues) => Promise<string[]>;
  applyPasswords: (secrets: string[]) => Promise<{ temp: string[]; requeued: string[] }>;
  clearTempPasswords: () => Promise<void>;
  passwords: () => Promise<{ library: PasswordEntryDto[]; temp: string[] }>;
  addPassword: (secret: string, note?: string) => Promise<PasswordEntryDto>;
  removePassword: (ident: string) => Promise<void>;
  /** 关闭错误提示；下一次成功操作也会自动清空 */
  clearError: () => void;
  /** 关闭批次完成摘要 */
  clearBatch: () => void;
}

export interface EngineState {
  mode: Mode;
  tasks: Task[];
  session: SessionDto | null;
  counts: CountsDto | null;
  settings: SettingsValues;
  error: string | null;
  connected: boolean;
  actions: EngineActions;
  /** 单次失败的操作会写进这里，界面可以提示 */
  lastError: string | null;
  /** 最近一个批次的完成摘要 */
  batch: { counts: CountsDto } | null;
}

const FLUSH_MS = 120;

export function useEngine(): EngineState {
  const [mode, setMode] = useState<Mode>('connecting');
  const [dtos, setDtos] = useState<Record<string, TaskDto>>({});
  const [sampleTasks, setSampleTasks] = useState<Task[] | null>(null);
  const [session, setSession] = useState<SessionDto | null>(null);
  const [counts, setCounts] = useState<CountsDto | null>(null);
  const [settings, setSettings] = useState<SettingsValues>(SAMPLE_SETTINGS);
  const [lastError, setLastError] = useState<string | null>(null);
  const [batch, setBatch] = useState<{ counts: CountsDto } | null>(null);

  const dirty = useRef(false);
  const buffer = useRef<Record<string, TaskDto | null>>({});
  const timer = useRef<number | null>(null);
  const lastSeq = useRef(0);

  const flush = useCallback(() => {
    if (!dirty.current) return;
    dirty.current = false;
    const patch = buffer.current;
    buffer.current = {};
    setDtos((prev) => {
      const next = { ...prev };
      for (const [id, dto] of Object.entries(patch)) {
        if (dto === null) delete next[id];
        else next[id] = dto;
      }
      return next;
    });
  }, []);

  const schedule = useCallback(() => {
    dirty.current = true;
    if (timer.current !== null) return;
    timer.current = window.setTimeout(() => {
      timer.current = null;
      flush();
    }, FLUSH_MS);
  }, [flush]);

  const onEvent = useCallback(
    (event: EngineEventDto) => {
      // SSE 重连时 Last-Event-ID 之外的兜底：按 seq 去重，旧事件直接丢。
      if (event.seq && event.seq <= lastSeq.current) return;
      if (event.seq) lastSeq.current = event.seq;
      switch (event.type) {
        case 'snapshot': {
          const snap = event.data as unknown as SnapshotDto;
          lastSeq.current = Math.max(lastSeq.current, snap.seq ?? 0);
          const next: Record<string, TaskDto> = {};
          for (const dto of snap.tasks ?? []) next[dto.id] = dto;
          setDtos(next);
          setSession(snap.session ?? null);
          setCounts(snap.counts ?? null);
          if (snap.settings) setSettings((s) => ({ ...s, ...fromPayload(snap.settings) }));
          break;
        }
        case 'task.added':
        case 'task.updated':
        case 'task.progress': {
          const dto = event.data.task as TaskDto | undefined;
          if (dto?.id) {
            buffer.current[dto.id] = dto;
            schedule();
          }
          break;
        }
        case 'task.removed': {
          const id = (event.data.taskId ?? event.data.id) as string | undefined;
          if (id) {
            buffer.current[id] = null;
            schedule();
          }
          break;
        }
        case 'tasks.cleared': {
          // 清空是整个列表的动作：丢缓冲，再拉一次快照（可能还有没跑完的任务）
          buffer.current = {};
          void api
            .snapshot()
            .then((snap) => {
              const next: Record<string, TaskDto> = {};
              for (const dto of snap.tasks ?? []) next[dto.id] = dto;
              setDtos(next);
              setSession(snap.session ?? null);
              setCounts(snap.counts ?? null);
            })
            .catch(() => setDtos({}));
          break;
        }
        case 'session': {
          setSession((s) => ({ ...(s ?? ({} as SessionDto)), ...(event.data.session ?? {}) }));
          break;
        }
        case 'settings.changed': {
          if (event.data.settings) {
            setSettings((s) => ({ ...s, ...fromPayload(event.data.settings) }));
          }
          break;
        }
        case 'batch.done': {
          const batchCounts = event.data.counts as CountsDto | undefined;
          if (batchCounts) {
            setCounts(batchCounts);
            setBatch({ counts: batchCounts });
          }
          break;
        }
        case 'engine.error': {
          setLastError(String(event.data.message ?? '引擎报错'));
          break;
        }
        default:
          break;
      }
    },
    [schedule],
  );

  useEffect(() => {
    const TOKEN_KEY = 'pk.token';
    const params = new URLSearchParams(window.location.search);
    const queryToken = params.get('t');
    let token = queryToken;
    if (queryToken) {
      let persisted = false;
      try {
        window.sessionStorage.setItem(TOKEN_KEY, queryToken);
        persisted = window.sessionStorage.getItem(TOKEN_KEY) === queryToken;
      } catch {
        persisted = false;
      }
      // 只有写进 sessionStorage 后才擦除地址栏 ?t=，确保按 F5 刷新不会掉回 demo 假数据
      if (persisted) {
        params.delete('t');
        const rest = params.toString();
        const cleanUrl =
          window.location.pathname + (rest ? `?${rest}` : '') + window.location.hash;
        window.history.replaceState(null, '', cleanUrl);
      }
    } else {
      try {
        token = window.sessionStorage.getItem(TOKEN_KEY);
      } catch {
        token = null;
      }
    }
    if (!token) {
      setMode('demo');
      setSampleTasks(seedTasks);
      return;
    }
    configure({ token });
    let cancel: (() => void) | null = null;
    let disposed = false;

    api
      .snapshot()
      .then((snap) => {
        if (disposed) return;
        const next: Record<string, TaskDto> = {};
        for (const dto of snap.tasks ?? []) next[dto.id] = dto;
        setDtos(next);
        setSession(snap.session ?? null);
        setCounts(snap.counts ?? null);
        lastSeq.current = snap.seq ?? 0;
        if (snap.settings) setSettings((s) => ({ ...s, ...fromPayload(snap.settings) }));
        setMode('live');
        cancel = api.events(onEvent, snap.seq ?? 0);
      })
      .catch((err) => {
        if (disposed) return;
        setLastError(err instanceof EngineError ? err.message : String(err));
        setMode('demo');
        setSampleTasks(seedTasks);
      });

    return () => {
      disposed = true;
      cancel?.();
      if (timer.current !== null) window.clearTimeout(timer.current);
    };
  }, [onEvent]);

  const reload = useCallback(async () => {
    try {
      const snap = await api.snapshot();
      const next: Record<string, TaskDto> = {};
      for (const dto of snap.tasks ?? []) next[dto.id] = dto;
      setDtos(next);
      setSession(snap.session ?? null);
      setCounts(snap.counts ?? null);
      lastSeq.current = Math.max(lastSeq.current, snap.seq ?? 0);
      setLastError(null);
    } catch (err) {
      setLastError(err instanceof EngineError ? err.message : String(err));
    }
  }, []);

  const run = useCallback(async (fn: () => Promise<unknown>) => {
    try {
      await fn();
      setLastError(null);
    } catch (err) {
      setLastError(err instanceof EngineError ? err.message : String(err));
    }
  }, []);

  const actions = useMemo<EngineActions>(
    () => ({
      start: () =>
        run(async () => {
          const next = await api.start();
          setSession(next);
        }),
      pause: () =>
        run(async () => {
          const next = await api.pause();
          setSession(next);
        }),
      resume: () =>
        run(async () => {
          const next = await api.resume();
          setSession(next);
        }),
      retryAll: () =>
        run(async () => {
          const res = await api.retryAll();
          if (res?.session) setSession(res.session);
        }),
      addPaths: async (paths) => {
        if (mode !== 'live') {
          setLastError('演示模式：没有引擎，添加只是提示');
          return { ids: [], skipped: paths };
        }
        try {
          const result = await api.addTasks(paths);
          setLastError(null);
          return result;
        } catch (err) {
          setLastError(err instanceof EngineError ? err.message : String(err));
          return { ids: [], skipped: paths };
        }
      },
      retry: (id) => run(() => api.retry(id)),
      retryRename: async (id, rjcode) => {
        if (mode !== 'live') throw new Error('演示模式：没有引擎，无法重命名');
        const result = await api.retryRename(id, rjcode);
        if (result.task.state !== 'done') {
          const reason = result.task.error?.message || '还是没匹配到作品，请检查 RJ';
          throw new Error(`重命名未成功：${reason}`);
        }
      },
      setRj: async (id, rjcode) => {
        if (mode !== 'live') throw new Error('演示模式：没有引擎，无法补 RJ');
        const result = await api.setRj(id, rjcode);
        if (result.task.state === 'needs_attention') {
          const reason = result.task.error?.message || '还是没匹配到作品，请检查 RJ';
          throw new Error(`仍未改名：${reason}`);
        }
      },
      skip: (id) => run(() => api.skip(id)),
      cancel: (id) => run(() => api.cancel(id)),
      remove: (id) =>
        run(async () => {
          await api.remove(id);
          await reload();
        }),
      clearTasks: () =>
        run(async () => {
          await api.clearTasks();
          await reload();
        }),
      refresh: () => reload(),
      reveal: (id) => run(() => (mode === 'live' ? api.reveal(id) : Promise.resolve())),
      revealTarget: (target) =>
        run(() => (mode === 'live' ? api.revealTarget(target) : Promise.resolve())),
      taskPassword: (id, secret, remember) =>
        run(() => api.taskPassword ? api.taskPassword(id, secret, remember) : Promise.resolve()),
      applyPasswords: async (secrets) => {
        if (mode !== 'live') {
          setLastError('演示模式：没有引擎，密码只是存着');
          return { temp: secrets, requeued: [] };
        }
        try {
          const result = await api.applyPasswords(secrets);
          setLastError(null);
          return result;
        } catch (err) {
          setLastError(err instanceof EngineError ? err.message : String(err));
          return { temp: [], requeued: [] };
        }
      },
      clearTempPasswords: () => run(() => api.clearTempPasswords()),
      passwords: () => api.passwords(),
      addPassword: (secret, note = '') => api.addPassword(secret, note),
      removePassword: (ident) => run(() => api.removePassword(ident)),
      clearError: () => setLastError(null),
      clearBatch: () => setBatch(null),
      saveSettings: async (values) => {
        if (mode !== 'live') {
          setSettings(values);
          return [];
        }
        try {
          const result = await api.saveSettings(toPayload(values));
          setSettings((s) => ({ ...s, ...fromPayload(result.settings) }));
          setLastError(null);
          return result.warnings ?? [];
        } catch (err) {
          setLastError(err instanceof EngineError ? err.message : String(err));
          return [];
        }
      },
    }),
    [mode, run, reload],
  );

  const tasks = useMemo(() => {
    if (mode !== 'live') return sampleTasks ?? [];
    return buildTree(Object.values(dtos));
  }, [mode, dtos, sampleTasks]);

  return {
    mode,
    tasks,
    session,
    counts,
    settings,
    error: null,
    connected: mode === 'live',
    actions,
    lastError,
    batch,
  };
}
