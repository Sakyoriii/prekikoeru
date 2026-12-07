import { useEffect, useState } from 'react';
import { PILL, PK_NO_MATCH, ST, fmt, fmtSpeed, isInterrupted, rollup, stepsFor } from '../lib';
import { api, type TaskDetailDto } from '../api';
import type { Task } from '../types';

interface Props {
  task: Task | null;
  live: boolean;
  onClose: () => void;
  onPrimary: (t: Task) => void;
  onReveal: (t: Task) => void;
  onDelete: (t: Task) => void;
}

const OP_LABEL: Record<string, string> = {
  classify: '解压调度',
  unnest: '去套娃',
  merge_child: '合并分卷',
  rename_root: '重命名根目录',
  rename: '重命名',
  filter: '过滤命中',
  warning: '警告',
  nested: '发现子包',
  extract: '解压',
  insert_rj: '补 RJ 号',
  discard_source: '清理源包',
};

function opRow(op: Record<string, unknown>): { label: string; detail: string; warn: boolean } {
  const kind = String(op.op ?? '');
  const label = OP_LABEL[kind] ?? kind;
  const detail = String(
    op.to ?? op.path ?? op.message ?? op.note ?? op.rule ?? op.from ?? op.rjcode ?? '',
  );
  return { label, detail, warn: kind === 'warning' };
}

function shorten(text: string, max = 46): string {
  if (text.length <= max) return text;
  const head = Math.ceil((max - 1) / 2);
  const tail = Math.floor((max - 1) / 2);
  return text.slice(0, head) + '…' + text.slice(-tail);
}

export default function Drawer({ task, live, onClose, onPrimary, onReveal, onDelete }: Props) {
  const [detail, setDetail] = useState<TaskDetailDto | null>(null);
  const [treeAll, setTreeAll] = useState(false);
  const taskId = task?.id ?? null;
  const stamp = task ? `${task.state}:${task.stage}:${task.kids.length}` : '';

  useEffect(() => {
    setDetail(null);
    setTreeAll(false);
    if (!taskId || !live) return;
    let alive = true;
    api
      .taskDetail(taskId)
      .then((d) => {
        if (alive) setDetail(d);
      })
      .catch(() => {
        /* 抽屉里的附加信息拿不到时静默降级，主体仍可操作 */
      });
    return () => {
      alive = false;
    };
  }, [taskId, live, stamp]);

  if (!task) {
    return <aside className="drawer" aria-hidden="true" />;
  }
  const r = rollup(task);
  const st = ST[r.state];
  const [bg, fg] = PILL[r.state];
  const steps = stepsFor(task);
  const primaryLabel =
    r.state === 'failed'
      ? '重试'
      : r.state === 'password'
        ? '补充密码'
        : r.state === 'attention'
          ? detail?.state === 'interrupted' || isInterrupted(task)
            ? '恢复'
            : task.errorCode === PK_NO_MATCH
              ? '补 RJ'
              : '重试'
          : r.state === 'queued'
            ? '跳过'
            : r.state === 'running'
              ? '取消'
              : r.state === 'skipped'
                ? '重新处理'
                : '打开输出目录';

  const ops = (detail?.operations ?? []).slice(-40).reverse();
  const entries = detail?.archive?.entries ?? [];
  const shown = treeAll ? entries : entries.slice(0, 120);
  const hidden = entries.length - shown.length;
  const password = detail?.password;
  // 最新一条解压调度记录：是否按条目并行、为什么。
  const schedule = (detail?.operations ?? [])
    .slice()
    .reverse()
    .find((op) => op.op === 'classify');
  const scheduleP = Number(schedule?.parallelism ?? 0);
  const scheduleInternal = Boolean(schedule?.internalThreads);
  const scheduleNote = schedule ? String(schedule.note ?? '') : '';

  return (
    <aside className="drawer" aria-hidden="false">
      <div className="dr-head">
        <div style={{ minWidth: 0 }}>
          <div className="dr-rj">{task.rj}</div>
          <div className="dr-title">{task.title}</div>
        </div>
        <button className="dr-close" aria-label="关闭" onClick={onClose}>
          ×
        </button>
      </div>

      <div className="dr-body">
        <div className="dr-status">
          <span className="pill" style={{ background: bg, color: fg }}>
            <i style={{ background: st.color }} />
            {st.label}
          </span>
          <span className="dr-meta">
            {task.t}
            {task.size > 0 ? ` · ${fmt(task.size)}` : ''}
            {task.speedMbps > 0 ? ` · 写入 ${fmtSpeed(task.speedMbps)}` : ''}
            {task.kids.length ? ` · ${task.kids.length} 个子包` : ''}
          </span>
        </div>

        <div className="dr-sec">
          <h5>来源</h5>
          <div className="dr-path">{task.path}</div>
        </div>

        {detail?.outputRoot && (
          <div className="dr-sec">
            <h5>输出目录</h5>
            <div className="dr-path">{detail.outputRoot}</div>
          </div>
        )}

        {schedule && (
          <div className="dr-sec">
            <h5>解压方式</h5>
            <div className="dr-par">
              <span className={`tag ${scheduleP > 1 ? 'par' : ''}`}>
                {scheduleP > 1
                  ? `并行 ×${scheduleP}`
                  : scheduleInternal
                    ? '单进程 · 7z 内部多线程'
                    : '单线程'}
              </span>
              {scheduleNote && <span className="dr-meta">{scheduleNote}</span>}
            </div>
          </div>
        )}

        <div className="dr-sec">
          <h5>处理步骤</h5>
          <ol className="steps">
            {steps.map((s) => (
              <li key={s.name} className={s.cls}>
                <i className="ic">{s.cls === 'done' ? '✓' : ''}</i>
                <span>{s.name}</span>
                <em />
              </li>
            ))}
          </ol>
        </div>

        {ops.length > 0 && (
          <div className="dr-sec">
            <h5>
              处理记录<span className="h5note">{ops.length} 条</span>
            </h5>
            <ul className="ops">
              {ops.map((op, i) => {
                const row = opRow(op);
                return (
                  <li key={i} className={row.warn ? 'warn' : ''}>
                    <b>{row.label}</b>
                    {row.detail && <span title={row.detail}>{shorten(row.detail)}</span>}
                  </li>
                );
              })}
            </ul>
          </div>
        )}

        {detail?.archive && (
          <div className="dr-sec">
            <h5>
              包内结构
              <span className="h5note">
                {entries.length} 项 · {detail.archive.format ?? '?'}
                {detail.archive.isSplit ? ` · ${detail.archive.volumeCount} 卷` : ''}
              </span>
            </h5>
            {entries.length === 0 ? (
              <div className="dr-empty">这个包没有条目（可能是纯目录或还没列出来）</div>
            ) : (
              <>
                <ul className="tree">
                  {shown.map((e, i) => {
                    const depth = e.path.split('/').length - 1;
                    const name = e.path.split('/').filter(Boolean).pop() ?? e.path;
                    return (
                      <li
                        key={i}
                        className={e.isDir ? 'dir' : ''}
                        style={{ paddingLeft: 4 + depth * 11 }}
                      >
                        <span className="tn" title={e.path}>
                          {name}
                          {e.encrypted && (
                            <i className="lock" title="加密">
                              🔒
                            </i>
                          )}
                        </span>
                        {!e.isDir && <span className="ts">{fmt(e.size / 1e9)}</span>}
                      </li>
                    );
                  })}
                </ul>
                {hidden > 0 && (
                  <button className="more" onClick={() => setTreeAll(true)}>
                    还有 {hidden} 项，显示全部
                  </button>
                )}
              </>
            )}
          </div>
        )}

        {detail?.outputs && detail.outputs.length > 0 && (
          <div className="dr-sec">
            <h5>
              输出文件<span className="h5note">{detail.outputs.length} 项</span>
            </h5>
            <ul className="tree">
              {detail.outputs.slice(0, 120).map((item, i) => {
                const depth = item.path.split('/').length - 1;
                const name = item.path.split('/').filter(Boolean).pop() ?? item.path;
                return (
                  <li
                    key={i}
                    className={item.isDir ? 'dir' : ''}
                    style={{ paddingLeft: 4 + depth * 11 }}
                  >
                    <span className="tn" title={item.path}>
                      {name}
                    </span>
                    {!item.isDir && <span className="ts">{fmt(item.size / 1e9)}</span>}
                  </li>
                );
              })}
            </ul>
          </div>
        )}

        {password && (
          <div className="dr-sec">
            <h5>密码</h5>
            <div className="dr-pw">
              {password.used ? (
                <>
                  <code>{password.secret}</code>
                  <span>本次已用 · 尝试 {password.attempts} 次</span>
                </>
              ) : (
                <span>没有用到密码（压缩包未加密）</span>
              )}
            </div>
          </div>
        )}

        {detail?.error && (r.state === 'failed' || r.state === 'attention') && (
          <div className="dr-err">
            <b>
              {detail.error.code}
              {detail.error.stage ? ` · ${detail.error.stage}` : ''}
            </b>
            <p>{detail.error.message}</p>
            {detail.error.detail && (
              <p style={{ fontSize: 11, color: '#6b7480', wordBreak: 'break-all' }}>
                {detail.error.detail}
              </p>
            )}
          </div>
        )}
      </div>

      <div className="dr-foot">
        <button className="btn primary" style={{ flex: 1 }} onClick={() => onPrimary(task)}>
          {primaryLabel}
        </button>
        <button className="btn" onClick={() => onReveal(task)}>在资源管理器中显示</button>
        <button
          className="btn danger"
          onClick={() => onDelete(task)}
          title="只从列表里删掉，不影响输出文件"
        >
          删除
        </button>
      </div>
    </aside>
  );
}
