import { useEffect, useRef, useState } from 'react';
import { api } from '../../api';

interface Props {
  /** 当前目录名里的 RJ，作为预填 */
  initial: string;
  /** 包内匹配到的多个 RJ，下拉里可选；带作品名 */
  candidates?: string[];
  /** true = 添加后提前补（还没失败）；false = 待补 RJ 时补 */
  early?: boolean;
  onClose: () => void;
  /** 成功由上层关闭；失败抛错，这里内联显示 */
  onSubmit: (rjcode: string) => Promise<void>;
}

const RJ = /^[RBV]J\d{6,8}$/i;

export default function RjPrompt({
  initial,
  candidates = [],
  early = false,
  onClose,
  onSubmit,
}: Props) {
  const [value, setValue] = useState(initial);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState(candidates.length > 0);
  const [titles, setTitles] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(false);
  const combo = useRef<HTMLDivElement>(null);
  const ready = RJ.test(value.trim());

  // 候选作品名按需查（走 DLsite 缓存）；拿不到就只显示 RJ
  useEffect(() => {
    if (candidates.length === 0) return;
    let alive = true;
    setLoading(true);
    api
      .resolveRjTitles(candidates)
      .then(({ works }) => {
        if (!alive) return;
        const map: Record<string, string> = {};
        for (const work of works) map[work.rj] = work.title;
        setTitles(map);
      })
      .catch(() => {
        /* 名字只是辅助，接口失败不影响选 RJ */
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [candidates.join(',')]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (!combo.current?.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  const submit = async () => {
    if (!ready || busy) return;
    setBusy(true);
    setError('');
    try {
      await onSubmit(value.trim().toUpperCase());
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setBusy(false);
    }
  };

  const titleOf = (rj: string) => {
    if (rj in titles) return titles[rj] || '未取到作品名';
    return loading ? '读取作品名…' : '';
  };

  return (
    <>
      <div className="modal-head">
        <h3>补充 RJ 号</h3>
        <button className="x" onClick={onClose} aria-label="关闭">
          ×
        </button>
      </div>

      <div className="modal-main" style={{ display: 'block', padding: '16px 18px' }}>
        <p className="pg-desc" style={{ margin: '0 0 14px' }}>
          {early ? (
            <>
              文件名里没有识别到 RJ。补上正确的 RJ 后，改名时会优先使用它，
              <b>不会重新解压</b>。
            </>
          ) : (
            <>
              这个目录的 RJ 在 DLsite 上没查到（可能拼错或已下架）。填正确的 RJ 后
              <b>只重跑重命名</b>，不会重新解压。
            </>
          )}
        </p>

        <div className="field rj-field">
          <label>RJ 号</label>
          <div className={open ? 'rj-combo open' : 'rj-combo'} ref={combo}>
            <div className="rj-input-row">
              <input
                type="text"
                autoFocus
                placeholder="例：RJ123456"
                value={value}
                onChange={(e) => {
                  setValue(e.target.value);
                  setError('');
                }}
                onFocus={() => {
                  if (candidates.length > 0) setOpen(true);
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    if (open && candidates.length > 0) {
                      setOpen(false);
                      return;
                    }
                    void submit();
                  }
                }}
              />
              {candidates.length > 0 && (
                <button
                  type="button"
                  className="rj-caret"
                  aria-label="选择候选 RJ"
                  aria-expanded={open}
                  onClick={() => setOpen((v) => !v)}
                >
                  ▾
                </button>
              )}
            </div>
            {open && candidates.length > 0 && (
              <div className="rj-menu" role="listbox">
                {candidates.map((rj) => (
                  <button
                    type="button"
                    key={rj}
                    role="option"
                    aria-selected={value.trim().toUpperCase() === rj}
                    className={value.trim().toUpperCase() === rj ? 'on' : ''}
                    onClick={() => {
                      setValue(rj);
                      setError('');
                      setOpen(false);
                    }}
                  >
                    <b>{rj}</b>
                    <span title={titles[rj] || ''}>{titleOf(rj)}</span>
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>
        {error && <p className="rj-error">{error}</p>}
      </div>

      <div className="modal-foot">
        <div className="grow" />
        <button className="btn sm" onClick={onClose}>
          取消
        </button>
        <button className="btn sm primary" disabled={!ready || busy} onClick={() => void submit()}>
          {busy ? (early ? '保存中…' : '重命名中…') : early ? '保存 RJ' : '重命名'}
        </button>
      </div>
    </>
  );
}
