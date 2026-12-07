import { useEffect, useRef, useState } from 'react';
import { ST, type StateCounts } from '../lib';
import type { TaskState } from '../types';

interface Props {
  subtitle: string;
  counts: StateCounts;
  pendingPasswords: number;
  runLabel: string;
  runTitle?: string;
  runDisabled?: boolean;
  onAddFiles: () => void;
  onAddFolder: () => void;
  onOpenOutput: () => void;
  /** 回收站绝对路径；空串表示不开逻辑删除，不显示 split 箭头 */
  recyclePath: string;
  onOpenRecycle: () => void;
  onDiagnostics: () => void;
  onSettings: () => void;
  onPasswords: () => void;
  onTempPasswords: () => void;
  onToggleRun: () => void;
}

/** 迷你状态条的分段顺序；颜色取行首导轨色，保证和列表里的状态一致 */
const MINI_ORDER: TaskState[] = ['done', 'running', 'queued', 'failed', 'password', 'attention', 'skipped'];

export default function TopBar(props: Props) {
  const [menu, setMenu] = useState(false);
  const wrap = useRef<HTMLDivElement>(null);
  const [outMenu, setOutMenu] = useState(false);
  const outWrap = useRef<HTMLDivElement>(null);
  const closeTimer = useRef<number | null>(null);

  // 箭头和菜单之间有一小段空隙，指针穿过去时会先触发 mouseleave；
  // 所以不是立刻关，而是留一点时间给指针落进菜单里。
  const cancelClose = () => {
    if (closeTimer.current !== null) {
      window.clearTimeout(closeTimer.current);
      closeTimer.current = null;
    }
  };

  const scheduleClose = () => {
    cancelClose();
    closeTimer.current = window.setTimeout(() => setOutMenu(false), 160);
  };

  useEffect(() => () => cancelClose(), []);

  useEffect(() => {
    if (!menu) return;
    const onDown = (e: MouseEvent) => {
      if (!wrap.current?.contains(e.target as Node)) setMenu(false);
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [menu]);

  useEffect(() => {
    if (!outMenu) return;
    const onDown = (e: MouseEvent) => {
      if (!outWrap.current?.contains(e.target as Node)) setOutMenu(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOutMenu(false);
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [outMenu]);

  const pick = (fn: () => void) => () => {
    setMenu(false);
    fn();
  };

  // 分段宽度 = 该状态任务数；0/0 时没有分段，只留灰色空轨
  const segs = MINI_ORDER.filter((state) => props.counts[state] > 0).map((state) => ({
    state,
    color: ST[state].rail,
    count: props.counts[state],
  }));
  const miniTitle = segs.length
    ? segs.map((s) => `${ST[s.state].label} ${s.count}`).join(' · ')
    : '暂无任务';

  return (
    <header className="topbar">
      <div className="mark">pk</div>
      <div className="titles">
        <b>prekikoeru</b>
        <span>{props.subtitle}</span>
      </div>
      <div className="batch">
        <span className="k">本次</span>
        <span className="v">
          {props.counts.done} / {props.counts.all}
        </span>
        <div className="mini" title={miniTitle}>
          {segs.map((s) => (
            <i key={s.state} style={{ background: s.color, flex: s.count }} />
          ))}
        </div>
      </div>

      <div className="spacer" />

      <div className="menu-wrap" ref={wrap}>
        <button className="btn" onClick={() => setMenu((v) => !v)} aria-expanded={menu}>
          <span style={{ fontSize: 15, lineHeight: 1, marginRight: 1 }}>＋</span> 添加
        </button>
        {menu && (
          <div className="menu on">
            <button onClick={pick(props.onAddFiles)}>添加文件…</button>
            <button onClick={pick(props.onAddFolder)}>添加文件夹…</button>
            <div className="menu-note">也可以直接把压缩包拖进窗口</div>
          </div>
        )}
      </div>

      <div
        className={props.recyclePath ? 'menu-wrap btnsplit' : 'menu-wrap'}
        ref={outWrap}
        onMouseEnter={cancelClose}
        onMouseLeave={scheduleClose}
      >
        <button
          className={props.recyclePath ? 'btn left' : 'btn'}
          onClick={props.onOpenOutput}
        >
          打开输出目录
        </button>
        {props.recyclePath && (
          <>
            <button
              className="btn right"
              title="打开回收站"
              aria-label="打开回收站"
              aria-haspopup="menu"
              aria-expanded={outMenu}
              onMouseEnter={() => {
                cancelClose();
                setOutMenu(true);
              }}
              onFocus={() => setOutMenu(true)}
              onClick={() => setOutMenu(true)}
            >
              ▾
            </button>
            {outMenu && (
              <div
                className="menu on"
                role="menu"
                onMouseEnter={cancelClose}
                onMouseLeave={scheduleClose}
              >
                <button
                  role="menuitem"
                  onClick={() => {
                    cancelClose();
                    setOutMenu(false);
                    props.onOpenRecycle();
                  }}
                >
                  打开回收站
                </button>
                <div className="menu-note" title={props.recyclePath}>
                  {props.recyclePath}
                </div>
              </div>
            )}
          </>
        )}
      </div>
      <button className="btn" title="环境检查 + 最近日志" onClick={props.onDiagnostics}>
        诊断
      </button>

      <div className="pwsplit" role="group" aria-label="密码">
        <button
          className="pw-half tmp"
          title="粘贴一到多行密码，对当前所有待密码的包生效"
          onClick={props.onTempPasswords}
        >
          <i className="pw-bg" />
          <span className="pw-txt">
            临时密码
            {props.pendingPasswords > 0 && <b className="badge">{props.pendingPasswords}</b>}
          </span>
          <i className="pw-seam" />
        </button>
        <button className="pw-half db" title="长期保存的密码，命中的包自动使用" onClick={props.onPasswords}>
          密码库
        </button>
      </div>

      <button className="icon-btn" title="设置" aria-label="设置" onClick={props.onSettings}>
        <svg
          width="16"
          height="16"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.7"
          strokeLinecap="round"
          strokeLinejoin="round"
        >
          <circle cx="12" cy="12" r="3" />
          <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1.08-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.6a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9v.09a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" />
        </svg>
      </button>

      <button
        className="btn primary"
        title={props.runTitle}
        disabled={props.runDisabled}
        onClick={props.onToggleRun}
      >
        {props.runLabel}
      </button>
    </header>
  );
}
