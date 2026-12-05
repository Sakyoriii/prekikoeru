import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api, type PasswordEntryDto } from '../../api';

interface Row {
  id?: string;
  pw: string;
  note: string;
  hits: number;
  /** ISO 时间；'' 表示从未命中 */
  last: string;
  added: string;
}

type SortKey = 'hits' | 'last';

interface Editing {
  row: Row;
  secret: string;
  note: string;
}

const SAMPLE: Row[] = [
  { pw: 'kikoeru2023', note: '常用', hits: 3, last: '', added: '2026-09-12' },
  { pw: 'RJ01098812', note: '', hits: 0, last: '', added: '2026-10-30' },
  { pw: 'asoboo_2019', note: '', hits: 7, last: '', added: '2026-08-02' },
];

function toRow(e: PasswordEntryDto): Row {
  return {
    id: e.id,
    pw: e.secret,
    note: e.note ?? '',
    hits: e.hits ?? 0,
    last: e.last_hit_at ?? '',
    added: e.created_at ? e.created_at.slice(0, 10) : '—',
  };
}

function fmtLast(iso: string): string {
  return iso ? iso.replace('T', ' ').slice(0, 16) : '—';
}

function downloadText(filename: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: 'application/json' }));
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

function parseImport(text: string): Array<{ secret: string; note: string }> {
  const trimmed = text.trim();
  if (!trimmed) return [];
  try {
    const parsed = JSON.parse(trimmed) as unknown;
    const list = Array.isArray(parsed)
      ? parsed
      : Array.isArray((parsed as { entries?: unknown }).entries)
        ? (parsed as { entries: unknown[] }).entries
        : [];
    const result: Array<{ secret: string; note: string }> = [];
    for (const item of list) {
      if (typeof item === 'string') {
        if (item.trim()) result.push({ secret: item.trim(), note: '' });
      } else if (item && typeof item === 'object') {
        const obj = item as { secret?: unknown; password?: unknown; note?: unknown };
        const secret = String(obj.secret ?? obj.password ?? '').trim();
        if (secret) result.push({ secret, note: String(obj.note ?? '') });
      }
    }
    return result;
  } catch {
    // 兼容 password.txt：密码 [tab 添加日期 tab 命中 tab 最后命中]
    return trimmed
      .split(/\r?\n/)
      .map((line) => line.split('\t')[0].trim())
      .filter(Boolean)
      .map((secret) => ({ secret, note: '' }));
  }
}

export default function PasswordLibrary({ onClose, live }: { onClose: () => void; live: boolean }) {
  const [q, setQ] = useState('');
  const [sel, setSel] = useState(0);
  const [rows, setRows] = useState<Row[]>(live ? [] : SAMPLE);
  const [draft, setDraft] = useState<string | null>(null);
  const [editing, setEditing] = useState<Editing | null>(null);
  const [sort, setSort] = useState<{ key: SortKey; dir: 'asc' | 'desc' } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  const load = useCallback(async () => {
    if (!live) return;
    try {
      const data = await api.passwords();
      setRows(data.library.map(toRow));
      setErr(null);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }, [live]);

  useEffect(() => {
    void load();
  }, [load]);

  const filtered = useMemo(() => {
    const base = rows.filter((r) => r.pw.toLowerCase().includes(q.trim().toLowerCase()));
    if (sort === null) return base;
    const dir = sort.dir === 'asc' ? 1 : -1;
    return [...base].sort((a, b) => {
      if (sort.key === 'hits') return (a.hits - b.hits) * dir;
      if (!a.last && !b.last) return 0;
      if (!a.last) return 1; // 从未命中的永远排最后
      if (!b.last) return -1;
      return a.last.localeCompare(b.last) * dir;
    });
  }, [rows, q, sort]);

  const toggleSort = (key: SortKey) => {
    setSort((prev) =>
      prev?.key === key ? { key, dir: prev.dir === 'desc' ? 'asc' : 'desc' } : { key, dir: 'desc' },
    );
  };

  const arrow = (key: SortKey) =>
    sort?.key === key ? (sort.dir === 'desc' ? ' ▼' : ' ▲') : '';

  const openAdd = () => {
    setErr(null);
    setDraft('');
  };

  const commitDraft = async () => {
    const secret = (draft ?? '').trim();
    setDraft(null);
    if (!secret) return;
    if (!live) {
      setRows((list) => [{ pw: secret, note: '', hits: 0, last: '', added: '今天' }, ...list]);
      return;
    }
    try {
      await api.addPassword(secret);
      await load();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  };

  const openEdit = () => {
    const row = filtered[sel];
    if (!row) return;
    setErr(null);
    setEditing({ row, secret: row.pw, note: row.note });
  };

  const saveEdit = async () => {
    if (!editing) return;
    const secret = editing.secret.trim();
    if (!secret) {
      setErr('密码不能为空');
      return;
    }
    setErr(null);
    if (!live) {
      setRows((list) =>
        list.map((r) => (r.pw === editing.row.pw ? { ...r, pw: secret, note: editing.note } : r)),
      );
      setEditing(null);
      return;
    }
    try {
      await api.updatePassword(editing.row.id ?? editing.row.pw, {
        secret,
        note: editing.note,
      });
      await load();
      setEditing(null);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  };

  const removeOne = async () => {
    const row = filtered[sel];
    if (!row) return;
    if (!live) {
      setRows((list) => list.filter((r) => r.pw !== row.pw));
      return;
    }
    try {
      await api.removePassword(row.id ?? row.pw);
      await load();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  };

  const exportRows = () => {
    const entries = rows.map((row) => ({
      secret: row.pw,
      note: row.note,
      hits: row.hits,
      last_hit_at: row.last || null,
      created_at: row.added,
    }));
    downloadText('prekikoeru-passwords.json', JSON.stringify({ version: 1, entries }, null, 2));
  };

  const importFile = async (file: File | undefined) => {
    if (!file) return;
    try {
      const parsed = parseImport(await file.text());
      if (parsed.length === 0) {
        setErr('没有识别到密码。');
        return;
      }
      if (!live) {
        setRows((list) => [
          ...parsed.map((item) => ({
            pw: item.secret,
            note: item.note,
            hits: 0,
            last: '',
            added: '今天',
          })),
          ...list,
        ]);
        return;
      }
      for (const item of parsed) {
        await api.addPassword(item.secret, item.note);
      }
      await load();
      setErr(`已导入 ${parsed.length} 条。`);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  };

  return (
    <>
      <div className="modal-head">
        <h3>密码库</h3>
        <button className="x" onClick={onClose} aria-label="关闭">
          ×
        </button>
      </div>

      <div className="mbody pw-body" style={{ padding: '0 0 14px' }}>
        {editing && (
          <div className="pw-editor">
            <b>编辑密码</b>
            <div className="field">
              <label>密码</label>
              <input
                autoFocus
                value={editing.secret}
                placeholder="粘贴或输入密码"
                onChange={(e) => setEditing({ ...editing, secret: e.target.value })}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') void saveEdit();
                  if (e.key === 'Escape') setEditing(null);
                }}
              />
            </div>
            <div className="field">
              <label>备注</label>
              <input
                value={editing.note}
                placeholder="可选"
                onChange={(e) => setEditing({ ...editing, note: e.target.value })}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') void saveEdit();
                  if (e.key === 'Escape') setEditing(null);
                }}
              />
            </div>
            <div className="pe-actions">
              <button className="btn sm" onClick={() => setEditing(null)}>
                取消
              </button>
              <button className="btn sm primary" onClick={() => void saveEdit()}>
                保存
              </button>
            </div>
          </div>
        )}

        <div className="db-bar">
          <input
            className="search"
            placeholder="搜索密码…"
            value={q}
            onChange={(e) => setQ(e.target.value)}
          />
          <span className="db-count">{rows.length} 条</span>
        </div>

        <table className="ptable">
          <thead>
            <tr>
              <th>密码</th>
              <th style={{ width: 120 }}>备注</th>
              <th className="sortable" style={{ width: 70 }} onClick={() => toggleSort('hits')}>
                命中{arrow('hits')}
              </th>
              <th className="sortable" style={{ width: 140 }} onClick={() => toggleSort('last')}>
                最近命中{arrow('last')}
              </th>
              <th style={{ width: 96 }}>添加时间</th>
            </tr>
          </thead>
          <tbody>
            {draft !== null && (
              <tr>
                <td colSpan={5}>
                  <input
                    className="mono"
                    autoFocus
                    placeholder="输入密码后回车保存"
                    value={draft}
                    onChange={(e) => setDraft(e.target.value)}
                    onBlur={() => void commitDraft()}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') void commitDraft();
                      if (e.key === 'Escape') setDraft(null);
                    }}
                    style={{ width: '100%', height: 26 }}
                  />
                </td>
              </tr>
            )}
            {filtered.map((r, i) => (
              <tr
                key={r.pw}
                className={i === sel ? 'sel' : ''}
                onClick={() => setSel(i)}
                onDoubleClick={() => navigator.clipboard?.writeText(r.pw)}
              >
                <td className="mono" title={r.pw}>{r.pw}</td>
                <td className="note" title={r.note}>{r.note}</td>
                <td>{r.hits}</td>
                <td>{fmtLast(r.last)}</td>
                <td>{r.added}</td>
              </tr>
            ))}
            {filtered.length === 0 && (
              <tr>
                <td colSpan={5} style={{ height: 60, textAlign: 'center', color: '#6b7480' }}>
                  {q ? '没有匹配的密码' : '还没有保存的密码'}
                </td>
              </tr>
            )}
          </tbody>
        </table>

        {err && <p style={{ margin: '8px 14px 0', fontSize: 12, color: '#cf222e' }}>{err}</p>}

        <p className="db-note">
          密码以明文保存在本地文件，界面上不做遮罩；只有实际用库里的密码解压成功才计一次命中。
        </p>
      </div>

      <div className="modal-foot">
        <button className="btn sm" onClick={openAdd}>
          ＋ 添加
        </button>
        <button className="btn sm" onClick={openEdit}>
          编辑
        </button>
        <button className="btn sm" onClick={() => void removeOne()}>
          删除
        </button>
        <button className="btn sm" onClick={() => fileInput.current?.click()}>
          导入…
        </button>
        <button className="btn sm" onClick={exportRows}>
          导出…
        </button>
        <input
          ref={fileInput}
          type="file"
          accept=".json,.txt,application/json,text/plain"
          style={{ display: 'none' }}
          onChange={(e) => {
            void importFile(e.target.files?.[0]);
            e.target.value = '';
          }}
        />
        <div className="grow" />
        <button className="btn sm primary" onClick={onClose}>
          完成
        </button>
      </div>
    </>
  );
}
