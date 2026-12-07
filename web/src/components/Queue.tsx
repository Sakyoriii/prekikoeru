import { ACTION, ST, countByState, doneKids, fmt, fmtSpeed, isInterrupted, isNoMatch, rollup, uid } from '../lib';
import type { Task } from '../types';
import type { Filter } from './FilterBar';

interface QueueProps {
  tasks: Task[];
  filter: Filter;
  selected: string | null;
  collapsed: Record<string, boolean>;
  onSelect: (t: Task) => void;
  onToggle: (key: string) => void;
  onAction: (t: Task) => void;
  /** 添加后提前补 RJ（文件名里没识别到时） */
  onAddRj: (t: Task) => void;
  onDelete: (t: Task) => void;
}

function matches(t: Task, f: Filter): boolean {
  if (f === 'all') return true;
  const s = rollup(t).state;
  if (f === 'running') return s === 'running' || s === 'queued';
  return s === f;
}

export default function Queue({
  tasks,
  filter,
  selected,
  collapsed,
  onSelect,
  onToggle,
  onAction,
  onAddRj,
  onDelete,
}: QueueProps) {
  const rows: React.ReactNode[] = [];

  const walk = (node: Task, depth: number) => {
    const r = rollup(node);
    const st = ST[r.state];
    const noMatch = isNoMatch(node);
    const interrupted = r.state === 'attention' && !noMatch && isInterrupted(node);
    const pct = noMatch ? '待补 RJ' : r.state === 'skipped' ? '—' : Math.round(r.p) + '%';
    const hasKids = node.kids.length > 0;
    const isCollapsed = collapsed[uid(node)] ?? node.open !== true;
    const action = noMatch
      ? { label: '补 RJ', cls: 'accent' }
      : interrupted
        ? { label: '恢复', cls: 'accent' }
        : ACTION[r.state];

    const cls = [
      'row',
      r.state,
      hasKids ? 'parent' : '',
      depth ? 'child' : '',
      isCollapsed && hasKids ? 'collapsed' : '',
      selected === uid(node) ? 'sel' : '',
    ]
      .filter(Boolean)
      .join(' ');

    rows.push(
      <div
        key={uid(node)}
        className={cls}
        style={
          {
            // 跳过/取消不画填充，避免整行变成一条"完成"的色带
            '--p':
              r.state === 'skipped'
                ? '0%'
                : `${Math.min(100, Math.max(0, r.p)).toFixed(1)}%`,
            '--depth': depth,
            '--rail': st.rail,
          } as React.CSSProperties
        }
        data-kids={node.kids.length}
        role="row"
        tabIndex={0}
        onClick={() => onSelect(node)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            onSelect(node);
          }
        }}
      >
        <div className="cell name">
          <div className="indent" />
          <button
            className="twisty"
            aria-label={isCollapsed ? '展开子包' : '收起子包'}
            onClick={(e) => {
              e.stopPropagation();
              if (hasKids) onToggle(uid(node));
            }}
          >
            ▾
          </button>
          <span className="rj">{node.rj}</span>
          <span className="title">{node.title}</span>
          {!node.hasRj && (r.state === 'queued' || r.state === 'running') && (
            <button
              className="rj-add"
              title="文件名里没有 RJ，可以现在补；改名时优先使用"
              onClick={(e) => {
                e.stopPropagation();
                onAddRj(node);
              }}
            >
              补 RJ
            </button>
          )}
          {node.size > 0 && <span className="meta">· {fmt(node.size)}</span>}
          {hasKids && (
            <span className="count">
              {doneKids(node)}/{node.kids.length} 子包
            </span>
          )}
          {r.state === 'running' && node.speedMbps > 0 && (
            <span className="speed">{fmtSpeed(node.speedMbps)}</span>
          )}
        </div>
        <div className="cell stage">{node.stage}</div>
        <div className="cell time">{node.t}</div>
        <div className="cell state">
          <span className="dot" style={{ background: st.color }} />
          {st.label}
          {noMatch && (
            <span className="sub" title="没匹配到 DLsite 作品，可补 RJ 后重命名">
              未匹配
            </span>
          )}
        </div>
        <div className={noMatch ? 'cell pct rj' : 'cell pct'}>{pct}</div>
        <div className="cell act">
          {action && (
            <button
              className={action.cls}
              onClick={(e) => {
                e.stopPropagation();
                onAction(node);
              }}
            >
              {action.label}
            </button>
          )}
          {(r.state === 'done' ||
            r.state === 'failed' ||
            r.state === 'skipped' ||
            r.state === 'password' ||
            r.state === 'attention') && (
            <button
              className="rowdel"
              title="从列表删除"
              aria-label="从列表删除"
              onClick={(e) => {
                e.stopPropagation();
                onDelete(node);
              }}
            >
              ×
            </button>
          )}
        </div>
        <div className="fill" />
        <div className="edge" />
      </div>,
    );

    if (hasKids && !isCollapsed) node.kids.forEach((k) => walk(k, depth + 1));
  };

  tasks.filter((t) => matches(t, filter)).forEach((t) => walk(t, 0));

  return (
    <main className="queue">
      <div className="head">
        <span>任务</span>
        <span>阶段</span>
        <span className="r" title="真正处理的时间，排队和等密码不算">
          用时
        </span>
        <span>状态</span>
        <span className="r">进度</span>
        <span />
      </div>
      {rows}
    </main>
  );
}

export function useCounts(tasks: Task[]) {
  return countByState(tasks);
}
