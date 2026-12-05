import { useEffect, useRef } from 'react';

interface Props {
  draft: string;
  waiting: string[];
  onDraft: (v: string) => void;
  onClose: () => void;
  onClear: () => void;
  onApply: () => void;
}

export default function TempPasswords({
  draft,
  waiting,
  onDraft,
  onClose,
  onClear,
  onApply,
}: Props) {
  const area = useRef<HTMLTextAreaElement>(null);
  const lines = draft
    .split('\n')
    .map((s) => s.trim())
    .filter(Boolean);
  const n = lines.length;

  useEffect(() => {
    area.current?.focus();
  }, []);

  return (
    <>
      <div className="modal-head">
        <h3>临时密码</h3>
        <button className="x" onClick={onClose} aria-label="关闭">
          ×
        </button>
      </div>

      <div className="modal-main" style={{ display: 'block', padding: '16px 18px' }}>
        <p className="pg-desc" style={{ margin: '0 0 10px' }}>
          一行一个，按顺序尝试；应用时整批覆盖当前临时密码，对等待密码的包生效。
        </p>
        <textarea
          ref={area}
          className="lines"
          rows={5}
          spellCheck={false}
          placeholder="一行一个密码"
          value={draft}
          onChange={(e) => onDraft(e.target.value)}
        />
        <div className="tmp-meta">
          <span>已识别 {n} 条</span>
          <span>·</span>
          <span>
            {waiting.length} 个包等待密码
            {waiting.length > 0 && <code>：{waiting.join('、')}</code>}
          </span>
        </div>
      </div>

      <div className="modal-foot">
        <button className="btn sm" onClick={onClear}>
          清空
        </button>
        <div className="grow" />
        <button className="btn sm" onClick={onClose}>
          关闭
        </button>
        <button className="btn sm primary" disabled={n === 0} onClick={onApply}>
          应用到 {waiting.length} 个待密码包
        </button>
      </div>
    </>
  );
}
