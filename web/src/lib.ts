import type { Rollup, Task, TaskState } from './types';

/** 状态词表：label 是界面上唯一允许出现的说法，rail 是行首 3px 导轨色 */
export const ST: Record<TaskState, { label: string; color: string; rail: string }> = {
  running: { label: '解压中', color: '#2f6feb', rail: '#4b8bf5' },
  queued: { label: '排队', color: '#9aa3ae', rail: '#cbd2db' },
  done: { label: '完成', color: '#1a7f37', rail: '#9cc6aa' },
  failed: { label: '失败', color: '#cf222e', rail: '#cf222e' },
  password: { label: '待密码', color: '#8a5d00', rail: '#c79b2e' },
  attention: { label: '需关注', color: '#7b3fd1', rail: '#8f63d8' },
  skipped: { label: '跳过', color: '#7c8592', rail: '#d3d8df' },
};

export const ACTION: Partial<Record<TaskState, { label: string; cls: string }>> = {
  failed: { label: '重试', cls: 'solid' },
  password: { label: '补密码', cls: 'accent' },
  attention: { label: '查看原因', cls: '' },
  queued: { label: '跳过', cls: '' },
  running: { label: '取消', cls: '' },
  done: { label: '打开', cls: 'ghosty' },
  skipped: { label: '重新处理', cls: '' },
};

/** DLsite 查不到作品：任务不算失败，只是还差一次改名 */
export const PK_NO_MATCH = 'PK-2003';
/** 上次退出时未完成的任务：启动恢复后可直接点「恢复」继续跑 */
export const PK_INTERRUPTED = 'PK-0003';

export function isNoMatch(t: Task): boolean {
  return t.state === 'attention' && t.errorCode === PK_NO_MATCH;
}

export function isInterrupted(t: Task): boolean {
  if (t.state === 'attention' && t.errorCode === PK_INTERRUPTED) return true;
  return t.kids.some((k) => isInterrupted(k));
}

export const PILL: Record<TaskState, [string, string]> = {
  running: ['#eaf1fe', '#1a55c0'],
  done: ['#e9f5ec', '#146c2e'],
  failed: ['#fdecec', '#b0242c'],
  password: ['#fdf3e0', '#8a5d00'],
  attention: ['#f2ebfc', '#6b32bd'],
  queued: ['#f1f3f6', '#5a6472'],
  skipped: ['#f1f3f6', '#5a6472'],
};

/** 造任务时只写关心的字段，其余给默认值 */
export function task(o: Partial<Task> & { rj: string; title: string }): Task {
  return {
    size: 1,
    state: 'queued',
    p: 0,
    t: '—',
    stage: '排队',
    speedMbps: 0,
    kids: [],
    ...o,
  } as Task;
}

export const fmt = (gb: number): string =>
  gb <= 0
    ? '—'
    : gb >= 1
      ? gb.toFixed(1) + ' GB'
      : gb >= 0.001
        ? Math.round(gb * 1024) + ' MB'
        : Math.max(1, Math.round(gb * 1024 * 1024)) + ' KB';

/** 写盘速度；0 表示还没采样到，不显示假的 0 MB/s。 */
export const fmtSpeed = (mbps: number): string =>
  mbps >= 100 ? `${Math.round(mbps)} MB/s` : mbps >= 10 ? `${mbps.toFixed(0)} MB/s` : `${mbps.toFixed(1)} MB/s`;

/**
 * 父行进度按体积加权；父行状态同时看父任务自身和子包，取「最坏」。
 * 只取子包会把父任务的 NEEDS_ATTENTION/FAILED 藏在子包的 done 后面。
 */
const SEVERITY: Record<TaskState, number> = {
  failed: 6,
  password: 5,
  attention: 4,
  running: 3,
  queued: 2,
  skipped: 1,
  done: 0,
};

export function rollup(node: Task): Rollup {
  if (!node.kids.length) {
    const p = node.state === 'done' || node.state === 'skipped' ? 100 : node.p;
    return { p, state: node.state, worst: node.state };
  }
  const total = node.kids.reduce((s, k) => s + k.size, 0) || 1;
  let p = 0;
  let worst: TaskState = node.state;
  for (const k of node.kids) {
    const r = rollup(k);
    p += (r.p * k.size) / total;
    if (SEVERITY[r.worst] > SEVERITY[worst]) worst = r.worst;
  }
  return { p, state: worst, worst };
}

export interface Step {
  name: string;
  cls: '' | 'done' | 'cur' | 'bad' | 'warn';
}

/** 处理步骤的静态推演：真实实现应由引擎返回已完成/当前/失败步骤 */
export function stepsFor(node: Task): Step[] {
  const names = ['解压', '去套娃', '补 RJ 号', '过滤', '重命名'];
  const r = rollup(node);
  let done = 0;
  let cur = -1;
  let bad = -1;
  let warn = -1;
  if (r.state === 'done' || r.state === 'skipped') done = 5;
  else if (r.state === 'failed') bad = 0;
  else if (r.state === 'password') cur = 0;
  else if (r.state === 'attention') {
    done = 4;
    warn = 4;
  } else if (r.state === 'running') {
    done = Math.min(4, Math.floor(r.p / 20));
    cur = done;
  } else cur = 0;

  return names.map((name, i) => ({
    name,
    cls: bad === i ? 'bad' : warn === i ? 'warn' : i < done ? 'done' : i === cur ? 'cur' : '',
  }));
}

export function findTask(list: Task[], key: string): Task | undefined {
  for (const n of list) {
    if (uid(n) === key) return n;
    const hit = findTask(n.kids, key);
    if (hit) return hit;
  }
  return undefined;
}

export function countByState(list: Task[]) {
  const counts = {
    all: 0, running: 0, queued: 0, done: 0, failed: 0, password: 0,
    attention: 0, skipped: 0,
  };
  for (const n of list) {
    counts.all++;
    counts[rollup(n).state]++;
  }
  return counts;
}

export type StateCounts = ReturnType<typeof countByState>;

export function doneKids(node: Task): number {
  return node.kids.filter((k) => rollup(k).state === 'done').length;
}

/** 列表（含任意层级子包）是否存在正在执行的任务。 */
export function hasRunningTask(list: Task[]): boolean {
  return list.some((t) => t.state === 'running' || hasRunningTask(t.kids));
}

/** 列表（含任意层级子包）是否存在排队中的任务。 */
export function hasQueuedTask(list: Task[]): boolean {
  return list.some((t) => t.state === 'queued' || hasQueuedTask(t.kids));
}

function isRestartableNode(t: Task): boolean {
  if (t.state === 'failed' || t.state === 'password') return true;
  if (t.state === 'skipped') return t.errorCode !== 'PK-0001';
  if (t.state === 'attention') return !isNoMatch(t);
  return false;
}

/** 统计「一键全部重启」会重新入队的任务数（与后端 TaskManager.retry_all 规则一致）。 */
export function countRestartable(list: Task[]): number {
  let total = 0;
  for (const t of list) {
    if (t.state === 'done' || isNoMatch(t)) {
      total += countRestartable(t.kids);
    } else if (isRestartableNode(t)) {
      total += 1 + countRestartable(t.kids);
    } else {
      total += countRestartable(t.kids);
    }
  }
  return total;
}

/** 行身份：优先用引擎 id，样例数据回落到 rj。 */
export const uid = (t: Task): string => t.id ?? t.rj;
