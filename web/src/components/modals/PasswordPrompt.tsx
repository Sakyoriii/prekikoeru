import { useState } from 'react';
import type { Task } from '../../types';

interface Props {
  task: Task;
  onClose: () => void;
  onUseOnce: (secret: string) => void;
  onSave: (secret: string) => void;
  onOpenMulti: () => void;
}

export default function PasswordPrompt({ task, onClose, onUseOnce, onSave, onOpenMulti }: Props) {
  const [secret, setSecret] = useState('');
  const [remember, setRemember] = useState(false);
  const ready = secret.trim().length > 0;
  return (
    <>
      <div className="modal-head">
        <h3>补充密码</h3>
        <button className="x" onClick={onClose} aria-label="关闭">
          ×
        </button>
      </div>

      <div className="modal-main" style={{ display: 'block', padding: '16px 18px' }}>
        <div className="pkg">
          <span>{task.rj}</span> &nbsp;{task.title}
        </div>
        <p className="pg-desc" style={{ margin: '6px 0 14px' }}>
          先用密码库里启用的密码试一遍，再试你输入的这条。
        </p>
        <div className="field" style={{ marginBottom: 6 }}>
          <label>密码</label>
          <input
            type="text"
            placeholder="粘贴或输入密码"
            autoFocus
            value={secret}
            onChange={(e) => setSecret(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && ready) {
                if (remember) onSave(secret.trim());
                else onUseOnce(secret.trim());
              }
            }}
          />
        </div>
        <label className="chk" style={{ marginLeft: 0 }}>
          <input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)} />{' '}
          记为 {task.rj} 的固定密码
        </label>
        <p style={{ margin: '10px 0 0', fontSize: 12, color: '#5f6874' }}>
          有多个包卡在同一个密码？
          <button className="linkbtn" onClick={onOpenMulti}>
            粘贴多行密码
          </button>
        </p>
      </div>

      <div className="modal-foot">
        <div className="grow" />
        <button className="btn sm" onClick={onClose}>
          取消
        </button>
        <button className="btn sm" disabled={!ready} onClick={() => onUseOnce(secret.trim())}>
          仅本次使用并重试
        </button>
        <button
          className="btn sm primary"
          disabled={!ready || !remember}
          title={remember ? '' : '先勾选「记为固定密码」'}
          onClick={() => onSave(secret.trim())}
        >
          存入密码库并重试
        </button>
      </div>
    </>
  );
}
