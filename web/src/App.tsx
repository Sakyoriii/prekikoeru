import { useEffect, useMemo, useState } from 'react';
import TopBar from './components/TopBar';
import FilterBar, { type Filter } from './components/FilterBar';
import Queue from './components/Queue';
import Drawer from './components/Drawer';
import Modal from './components/Modal';
import SettingsModal from './components/modals/SettingsModal';
import PasswordLibrary from './components/modals/PasswordLibrary';
import TempPasswords from './components/modals/TempPasswords';
import PasswordPrompt from './components/modals/PasswordPrompt';
import RjPrompt from './components/modals/RjPrompt';
import { useEngine } from './engine';
import { api } from './api';
import {
  PK_NO_MATCH,
  countByState,
  countRestartable,
  findTask,
  fmt,
  fmtSpeed,
  hasQueuedTask,
  hasRunningTask,
  isInterrupted,
  isNoMatch,
  rollup,
} from './lib';
import { toPayload } from './settingsMap';
import { DEFAULT_SETTINGS } from './types';
import type { FillMode, ModalState, SettingsValues, Task } from './types';

const DEMO_OUT_DIR = 'H:\\音声\\入库\\2026-11';

/** 桌面外壳（pywebview）注入的桥；浏览器里就是 undefined。 */
interface ShellApi {
  pick_files?: () => Promise<string[] | null> | string[] | null;
  pick_folder?: () => Promise<string | null> | string | null;
  open_path?: (path: string) => void;
  export_settings?: (text: string) => Promise<string | null> | string | null;
  import_settings?: () => Promise<string | null> | string | null;
}
/**
 * pywebview 的桥要等 `pywebviewready` 才注入；模块加载那一刻读到的永远是 undefined，
 * 所以放进 state 里，事件到了再补。
 */
function useShell(): ShellApi | undefined {
  const read = () => (window as unknown as { pywebview?: { api?: ShellApi } }).pywebview?.api;
  const [api, setApi] = useState<ShellApi | undefined>(read);
  useEffect(() => {
    const onReady = () => setApi(read());
    window.addEventListener('pywebviewready', onReady);
    onReady();
    return () => window.removeEventListener('pywebviewready', onReady);
  }, []);
  return api;
}

function fmtClock(sec: number): string {
  const s = Math.max(0, Math.floor(sec));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const ss = String(s % 60).padStart(2, '0');
  return h > 0 ? `${h}:${String(m).padStart(2, '0')}:${ss}` : `${m}:${ss}`;
}

export default function App() {
  const engine = useEngine();
  const shell = useShell();
  const { tasks, actions, mode } = engine;

  const [selected, setSelected] = useState<string | null>(null);
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  const [filter, setFilter] = useState<Filter>('all');
  const [modal, setModal] = useState<ModalState>(null);
  const [fillMode, setFillMode] = useState<FillMode>(() =>
    window.localStorage.getItem('pk.fillMode') === 'strip' ? 'strip' : 'row',
  );
  const [demoRunning, setDemoRunning] = useState(true);
  const [tempDraft, setTempDraft] = useState('');
  const [elapsed, setElapsed] = useState(0);
  const [draft, setDraft] = useState<SettingsValues>(engine.settings);
  const [dragging, setDragging] = useState(false);
  const [diagText, setDiagText] = useState('');

  // 文件拖进窗口时的遮罩。真正的入队由外壳接（pywebview 的 DOM drop，只有它拿得到路径）。
  useEffect(() => {
    const over = (e: DragEvent) => {
      if (e.dataTransfer?.types?.includes('Files')) {
        e.preventDefault();
        setDragging(true);
      }
    };
    const leave = (e: DragEvent) => {
      if (!e.relatedTarget) setDragging(false);
    };
    const drop = () => setDragging(false);
    window.addEventListener('dragenter', over);
    window.addEventListener('dragover', over);
    window.addEventListener('dragleave', leave);
    window.addEventListener('drop', drop);
    return () => {
      window.removeEventListener('dragenter', over);
      window.removeEventListener('dragover', over);
      window.removeEventListener('dragleave', leave);
      window.removeEventListener('drop', drop);
    };
  }, []);

  // 引擎推来的设置（snapshot / settings.changed）落到草稿；用户改的草稿在保存前不回写。
  useEffect(() => setDraft(engine.settings), [engine.settings]);

  const counts = countByState(tasks);
  const pendingPasswords = tasks.filter((t) => rollup(t).state === 'password');
  const selectedTask = selected ? findTask(tasks, selected) ?? null : null;
  const anyRunning = hasRunningTask(tasks);
  const anyQueued = hasQueuedTask(tasks);
  const anyActive = anyRunning || anyQueued;
  const restartable = countRestartable(tasks);
  const sessionState = mode === 'live' ? engine.session?.state : demoRunning ? 'running' : 'idle';

  // 右上角主控按钮按「有活动 / 全终止」实时联动：
  // - 有活动：未暂停且在跑/已启动 -> 暂停；手动暂停 -> 继续；新批次未启动 -> 开始
  // - 全终止：存在可重启任务 -> 全部重启；全部完成或空列表 -> 重置为「开始」（置灰）
  const runControl: {
    label: string;
    title: string;
    disabled: boolean;
    act: 'pause' | 'start' | 'retryAll' | 'noop';
  } = anyActive
    ? sessionState === 'paused'
      ? {
          label: '继续',
          title: anyRunning
            ? '当前任务结束后将暂停，点击立即继续处理排队任务'
            : '继续处理队列中的任务',
          disabled: false,
          act: 'start',
        }
      : sessionState === 'running' || anyRunning
        ? {
            label: '暂停',
            title: '暂停领取后续排队任务（当前解压任务平稳结束后停止）',
            disabled: false,
            act: 'pause',
          }
        : {
            label: '开始',
            title: '开始处理队列中的任务',
            disabled: false,
            act: 'start',
          }
    : restartable > 0
      ? {
          label: '全部重启',
          title: `一键重新启动 ${restartable} 个未完成或已停止的任务`,
          disabled: false,
          act: 'retryAll',
        }
      : {
          label: '开始',
          title: tasks.length === 0 ? '请先添加压缩包' : '所有任务均已完成',
          disabled: true,
          act: 'noop',
        };

  // 演示模式自己走秒；接了引擎就用引擎给的 elapsedSec（按过「开始」才计）。
  useEffect(() => {
    if (mode === 'live') return;
    const tick = setInterval(() => setElapsed((s) => s + 1), 1000);
    return () => clearInterval(tick);
  }, [mode]);

  useEffect(() => {
    document.body.classList.toggle('open', selectedTask !== null);
    document.body.classList.toggle('strip', fillMode === 'strip');
    try {
      window.localStorage.setItem('pk.fillMode', fillMode);
    } catch {
      /* 隐私模式禁用 localStorage 时忽略 */
    }
  }, [selectedTask, fillMode]);

  const total = useMemo(() => {
    // 跳过/取消的任务不算进度：它们没有"跑了多少"这回事。
    const live = tasks.filter((t) => rollup(t).state !== 'skipped');
    if (live.length === 0) return 0;
    const size = live.reduce((s, t) => s + t.size, 0);
    // 小文件（字节级）按体积加权会除零，退化成等权平均。
    if (size > 0) return live.reduce((s, t) => s + (rollup(t).p * t.size) / size, 0);
    return live.reduce((s, t) => s + rollup(t).p, 0) / live.length;
  }, [tasks]);

  const outDir = engine.settings?.output || DEMO_OUT_DIR;
  // 只有逻辑删除且配了回收站目录时，顶栏才把「打开输出目录」变成 split 按钮
  const recycleReady =
    mode === 'live' &&
    engine.settings?.deletionMode === 'recycle' &&
    Boolean(String(engine.settings?.recycle ?? '').trim());
  const clock = fmtClock(mode === 'live' ? (engine.session?.elapsedSec ?? 0) : elapsed);
  const conc = mode === 'live' ? engine.session?.concurrency : undefined;
  const parallelLabel = conc
    ? ` · ${conc.workers} 并行${conc.active7z > 0 ? ` · 7z ${conc.active7z}/${conc.limit7z}` : ''}`
    : '';
  const current = tasks.find((t) => rollup(t).state === 'running');
  const clearable = tasks.filter((t) => {
    const state = rollup(t).state;
    return state === 'done' || state === 'failed' || state === 'skipped';
  }).length;
  const closeModal = () => setModal(null);

  const onAction = (t: Task) => {
    const s = rollup(t).state;
    const id = t.id ?? t.rj;
    if (s === 'attention' && t.errorCode === PK_NO_MATCH) {
      setModal({
        kind: 'rjPrompt',
        taskId: id,
        rj: t.rj,
        candidates: t.rjCandidates ?? [],
        early: false,
      });
      return;
    }
    if (s === 'password') setModal({ kind: 'passwordPrompt', taskId: id });
    else if (
      s === 'failed' ||
      s === 'skipped' ||
      (s === 'attention' && !isNoMatch(t) && isInterrupted(t))
    )
      void actions.retry(id);
    else if (s === 'done') void actions.reveal(id);
    else if (s === 'queued') void actions.skip(id);
    else if (s === 'running') void actions.cancel(id);
    else if (s === 'attention') setSelected(id);
  };

  /** 添加后提前补 RJ（还没失败，不算错误） */
  const onAddRj = (t: Task) => {
    setModal({
      kind: 'rjPrompt',
      taskId: t.id ?? t.rj,
      rj: t.rj,
      candidates: t.rjCandidates ?? [],
      early: true,
    });
  };

  const onReveal = (t: Task) => {
    void actions.reveal(t.id ?? t.rj);
  };

  const onDelete = (t: Task) => {
    const id = t.id ?? t.rj;
    if (id === selected) setSelected(null);
    void actions.remove(id);
  };

  const onClearList = () => {
    setSelected(null);
    actions.clearBatch();
    void actions.clearTasks();
  };

  const onDrawerPrimary = (t: Task) => {
    const s = rollup(t).state;
    const id = t.id ?? t.rj;
    if (s === 'attention' && t.errorCode === PK_NO_MATCH) {
      setModal({
        kind: 'rjPrompt',
        taskId: id,
        rj: t.rj,
        candidates: t.rjCandidates ?? [],
        early: false,
      });
      return;
    }
    if (s === 'password') setModal({ kind: 'passwordPrompt', taskId: id });
    else if (s === 'failed' || s === 'skipped' || s === 'attention') void actions.retry(id);
    else if (s === 'queued') void actions.skip(id);
    else if (s === 'running') void actions.cancel(id);
    else if (s === 'done') void actions.reveal(id);
  };

  const openTempPasswords = () => {
    setModal({ kind: 'tempPasswords' });
    if (mode !== 'live') return;
    // 打开时从引擎拉当前 temp；不能拿演示数据或上次草稿冒充。
    void actions
      .passwords()
      .then((data) => setTempDraft(data.temp.join('\n')))
      .catch(() => {
        /* 错误由 engine 层 toast 提示；这里保持草稿不变 */
      });
  };

  const openDiagnostics = () => {
    setDiagText('正在检查环境并读取日志…');
    setModal({ kind: 'diagnostics' });
    if (mode !== 'live') {
      setDiagText('演示模式：没有引擎，无法读取诊断信息。');
      return;
    }
    void api
      .diagnostics()
      .then((data) => {
        const logs = data.logs.map((line) => line.text).join('\n');
        setDiagText(
          `${data.environment}\n\n任务计数：${JSON.stringify(data.counts)}\n输出：${data.output}\n\n--- 最近日志 ---\n${logs || '（暂无）'}`,
        );
      })
      .catch((err) => setDiagText(`诊断失败：${err instanceof Error ? err.message : String(err)}`));
  };

  const browseSettings = async (kind: 'output' | 'recycle' | 'sevenzip') => {
    if (shell) {
      if (kind === 'sevenzip') {
        const picked = await shell.pick_files?.();
        if (picked && picked[0]) setDraft((d) => ({ ...d, sevenzip: picked[0] }));
      } else {
        const picked = await shell.pick_folder?.();
        if (picked) setDraft((d) => ({ ...d, [kind]: picked }));
      }
      return;
    }
    const label = kind === 'output' ? '输出目录' : kind === 'recycle' ? '回收站目录' : '7z.exe 路径';
    const typed = window.prompt(`输入${label}（浏览器里没有文件对话框）`, draft[kind]);
    if (typed?.trim()) setDraft((d) => ({ ...d, [kind]: typed.trim() }));
  };

  /** 保存/校验前的检查：结果交给设置页内联展示，不再用系统 alert。 */
  const checkSettings = async (): Promise<{ errors: string[]; warnings: string[] }> => {
    if (mode !== 'live') return { errors: [], warnings: [] };
    try {
      const result = await api.validateSettings(toPayload(draft));
      return { errors: result.errors, warnings: result.warnings ?? [] };
    } catch (err) {
      return {
        errors: [`校验失败：${err instanceof Error ? err.message : String(err)}`],
        warnings: [],
      };
    }
  };

  const exportSettings = async () => {
    let text: string;
    try {
      text = (await api.exportSettings(toPayload(draft))).text;
    } catch (err) {
      window.alert(`导出失败：${err instanceof Error ? err.message : String(err)}`);
      return;
    }
    if (shell?.export_settings) {
      await shell.export_settings(text);
      return;
    }
    const url = URL.createObjectURL(new Blob([text], { type: 'application/yaml' }));
    const a = document.createElement('a');
    a.href = url;
    a.download = 'prekikoeru-settings.yaml';
    a.click();
    URL.revokeObjectURL(url);
  };

  const importSettings = async () => {
    let text: string | null = null;
    if (shell?.import_settings) {
      text = (await shell.import_settings()) ?? null;
    } else {
      text = await new Promise<string | null>((resolve) => {
        const input = document.createElement('input');
        input.type = 'file';
        input.accept = '.yaml,.yml,.json,application/yaml,application/json';
        input.onchange = () => {
          const file = input.files?.[0];
          if (!file) return resolve(null);
          void file.text().then(resolve);
        };
        input.click();
      });
    }
    if (!text) return;
    try {
      const parsed = await api.importSettings(text);
      const src = parsed.settings;
      const next: Record<string, unknown> = {};
      // 只认认识的键，别把外部文件的杂项灌进设置
      for (const key of Object.keys(DEFAULT_SETTINGS)) {
        if (key in src) next[key] = src[key];
      }
      const candidate = { ...draft, ...(next as Partial<SettingsValues>) };
      setDraft(candidate);
      void api
        .validateSettings(toPayload(candidate))
        .then((result) => {
          if (result.errors.length) window.alert(`导入的设置有问题：\n${result.errors.join('\n')}`);
        })
        .catch(() => {
          /* 校验接口失败不阻止导入，保存时还会再校验 */
        });
    } catch {
      window.alert('这个文件不是有效的设置 YAML/JSON。');
    }
  };

  const addFiles = async () => {
    const picked = await shell?.pick_files?.();
    if (picked && picked.length) {
      await actions.addPaths(picked as string[]);
      return;
    }
    if (shell) return; // 有外壳但用户取消了对话框
    const typed = window.prompt('浏览器里没有文件对话框，粘贴一个或多个路径（换行分隔）：');
    if (typed) {
      // 用 fromCharCode 拼分隔符，避免源码里出现转义反斜杠
      const lines = typed
        .split(String.fromCharCode(10))
        .map((x) => x.trim())
        .filter(Boolean);
      await actions.addPaths(lines);
    }
  };

  const addFolder = async () => {
    const picked = await shell?.pick_folder?.();
    if (picked) {
      await actions.addPaths([picked as string]);
      return;
    }
    if (shell) return;
    const typed = window.prompt('浏览器里没有文件夹对话框，粘贴一个目录路径：');
    if (typed) await actions.addPaths([typed.trim()]);
  };

  return (
    <>
      <TopBar
        subtitle={
          tasks.length === 0
            ? `暂无任务${parallelLabel}`
            : (() => {
                const totalSize = tasks.reduce((n, t) => n + t.size, 0);
                return `本次 ${counts.all} 个包${totalSize > 0 ? ` · ${fmt(totalSize)}` : ''}${parallelLabel}`;
              })()
        }
        counts={counts}
        pendingPasswords={pendingPasswords.length}
        runLabel={runControl.label}
        runTitle={runControl.title}
        runDisabled={runControl.disabled}
        onAddFiles={addFiles}
        onAddFolder={addFolder}
        onOpenOutput={() => {
          if (shell?.open_path) shell.open_path(outDir);
          else void actions.reveal('');
        }}
        recyclePath={recycleReady ? String(engine.settings?.recycle ?? '').trim() : ''}
        onOpenRecycle={() => void actions.revealTarget('recycle')}
        onDiagnostics={openDiagnostics}
        onSettings={() => setModal({ kind: 'settings', page: 'basic' })}
        onPasswords={() => setModal({ kind: 'passwords' })}
        onTempPasswords={openTempPasswords}
        onToggleRun={() => {
          if (runControl.disabled || runControl.act === 'noop') return;
          actions.clearBatch();
          if (mode === 'live') {
            if (runControl.act === 'pause') void actions.pause();
            else if (runControl.act === 'retryAll') void actions.retryAll();
            else void actions.start();
          } else {
            setDemoRunning((v) => !v);
          }
        }}
      />

      <FilterBar
        counts={counts}
        active={filter}
        onActive={setFilter}
        outDir={outDir}
        onChangeOutDir={() => setModal({ kind: 'settings', page: 'basic' })}
        onClear={onClearList}
        clearable={clearable}
      />

      <Queue
        tasks={tasks}
        filter={filter}
        selected={selected}
        collapsed={collapsed}
        onSelect={(t) => setSelected(t.id ?? t.rj)}
        onToggle={(key) => setCollapsed((c) => ({ ...c, [key]: !(c[key] ?? false) }))}
        onAction={onAction}
        onAddRj={onAddRj}
        onDelete={onDelete}
      />

      <Drawer
        task={selectedTask}
        live={mode === 'live'}
        onClose={() => setSelected(null)}
        onPrimary={onDrawerPrimary}
        onReveal={onReveal}
        onDelete={onDelete}
      />

      {modal && (
        <Modal
          size={
            modal.kind === 'settings' || modal.kind === 'diagnostics'
              ? undefined
              : modal.kind === 'passwords'
                ? 'md'
                : 'sm'
          }
          onClose={closeModal}
        >
          {modal.kind === 'settings' && (
            <SettingsModal
              page={modal.page}
              onPage={(page) => setModal({ kind: 'settings', page })}
              onClose={closeModal}
              values={draft}
              onChange={(patch) => setDraft((d) => ({ ...d, ...patch }))}
              fillMode={fillMode}
              onFillMode={setFillMode}
              onImport={importSettings}
              onExport={exportSettings}
              onBrowse={browseSettings}
              onValidate={checkSettings}
              live={mode === 'live'}
              canOpenPath={Boolean(shell?.open_path)}
              onOpenPath={(path) => {
                shell?.open_path?.(path);
              }}
              onSave={async () => {
                await actions.saveSettings(draft);
                closeModal();
              }}
            />
          )}
          {modal.kind === 'diagnostics' && (
            <>
              <div className="modal-head">
                <h3>诊断</h3>
                <button className="x" onClick={closeModal} aria-label="关闭">
                  ×
                </button>
              </div>
              <div className="modal-main" style={{ display: 'block', padding: '12px 16px' }}>
                <pre className="diag">{diagText}</pre>
              </div>
              <div className="modal-foot">
                <div className="grow" />
                <button className="btn sm primary" onClick={closeModal}>
                  关闭
                </button>
              </div>
            </>
          )}
          {modal.kind === 'passwords' && (
            <PasswordLibrary onClose={closeModal} live={mode === 'live'} />
          )}
          {modal.kind === 'tempPasswords' && (
            <TempPasswords
              draft={tempDraft}
              waiting={pendingPasswords.map((t) => t.rj)}
              onDraft={setTempDraft}
              onClose={closeModal}
              onClear={() => {
                setTempDraft('');
                if (mode === 'live') void actions.clearTempPasswords();
              }}
              onApply={async () => {
                const lines = tempDraft
                  .split(String.fromCharCode(10))
                  .map((s) => s.trim())
                  .filter(Boolean);
                const result = await actions.applyPasswords(lines);
                setTempDraft(result.temp.join('\n'));
                closeModal();
              }}
            />
          )}
          {modal.kind === 'passwordPrompt' && (
            <PasswordPrompt
              task={findTask(tasks, modal.taskId) as Task}
              onClose={closeModal}
              onUseOnce={async (secret) => {
                await actions.taskPassword(modal.taskId, secret, false);
                closeModal();
              }}
              onSave={async (secret) => {
                await actions.taskPassword(modal.taskId, secret, true);
                closeModal();
              }}
              onOpenMulti={() => setModal({ kind: 'tempPasswords' })}
            />
          )}
          {modal.kind === 'rjPrompt' && (
            <RjPrompt
              initial={modal.rj}
              candidates={modal.candidates}
              early={modal.early}
              onClose={closeModal}
              onSubmit={async (rjcode) => {
                await actions.setRj(modal.taskId, rjcode);
                closeModal();
              }}
            />
          )}
        </Modal>
      )}

      {dragging && (
        <div className="dragveil">
          <div className="dragveil-box">
            <b>松手加入队列</b>
            <span>压缩包或文件夹都行；入队后按「开始」才跑</span>
          </div>
        </div>
      )}

      {engine.lastError && (
        <div className="toast" role="alert">
          <span>{engine.lastError}</span>
          <button aria-label="关闭提示" onClick={() => actions.clearError()}>
            ×
          </button>
        </div>
      )}

      {engine.batch && (
        <div className="batchbar" role="status">
          <span>
            本批完成：完成 {engine.batch.counts.done} · 失败 {engine.batch.counts.failed} · 待密码{' '}
            {engine.batch.counts.needsPassword} · 需关注 {engine.batch.counts.needsAttention} · 跳过{' '}
            {engine.batch.counts.skipped}
          </span>
          <button aria-label="关闭批次摘要" onClick={() => actions.clearBatch()}>
            ×
          </button>
        </div>
      )}

      <footer className="foot">
        <div className="bar">
          <i style={{ width: `${total.toFixed(1)}%` }} />
        </div>
        <span>
          总进度 <b style={{ color: '#3f4855' }}>{Math.round(total)}%</b>
        </span>
        <span className="cur">
          当前{' '}
          {current
            ? `${current.rj} · ${current.stage}${
                current.speedMbps > 0 ? ` · 写入 ${fmtSpeed(current.speedMbps)}` : ''
              }`
            : '空闲'}
        </span>
        <div className="right">
          {mode !== 'live' && (
            <span title={engine.lastError ?? '没有连上引擎，界面用的是样例数据'}>演示模式</span>
          )}
          <span>
            已处理 {counts.done} / {counts.all} 个包
          </span>
          <span>已用 {clock}</span>
        </div>
      </footer>
    </>
  );
}
