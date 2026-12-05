import { useEffect, useState } from 'react';

import type { TaskState } from '../types';

export type Filter = 'all' | 'failed' | 'password' | 'attention' | 'running' | 'done';

interface Props {
  counts: Record<'all' | TaskState, number>;
  active: Filter;
  onActive: (f: Filter) => void;
  outDir: string;
  onChangeOutDir: () => void;
  onClear: () => void;
  /** 列表里已经结束、可以被清掉的任务数；0 时按钮不可点 */
  clearable: number;
}

const CHIPS: { id: Filter; label: string; dot?: string }[] = [
  { id: 'all', label: '全部' },
  { id: 'failed', label: '失败', dot: 'var(--bad)' },
  { id: 'password', label: '待密码', dot: 'var(--warn)' },
  { id: 'attention', label: '需关注', dot: 'var(--attn)' },
  { id: 'running', label: '进行中' },
  { id: 'done', label: '已完成' },
];

export default function FilterBar({
  counts,
  active,
  onActive,
  outDir,
  onChangeOutDir,
  onClear,
  clearable,
}: Props) {
  const [confirming, setConfirming] = useState(false);

  useEffect(() => {
    if (!confirming) return;
    const timer = window.setTimeout(() => setConfirming(false), 4000);
    return () => window.clearTimeout(timer);
  }, [confirming]);

  const clickClear = () => {
    if (!clearable) return;
    if (!confirming) {
      setConfirming(true);
      return;
    }
    setConfirming(false);
    onClear();
  };

  return (
    <div className="filters">
      {CHIPS.map((c) => {
        const n =
          c.id === 'running'
            ? counts.running + (counts.queued ?? 0)
            : c.id === 'done'
              ? counts.done
              : counts[c.id as keyof typeof counts];
        return (
          <button
            key={c.id}
            className={active === c.id ? 'chip on' : 'chip'}
            onClick={() => onActive(c.id)}
            aria-pressed={active === c.id}
          >
            {c.dot && <span className="dot" style={{ background: c.dot }} />}
            {c.label} <b>{n}</b>
          </button>
        );
      })}
      <button
        className={confirming ? 'chip clear armed' : 'chip clear'}
        onClick={clickClear}
        disabled={clearable === 0}
        title="从列表里清掉已经结束的任务（不影响输出文件）"
      >
        {confirming ? `确认清空 ${clearable} 条？` : '清空列表'}
      </button>

      <div className="out">
        <span>输出</span>
        <code>{outDir}</code>
        <button onClick={onChangeOutDir}>更改</button>
      </div>
    </div>
  );
}
