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

interface Draft {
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
  const [draft, setDraft] = useState<Draft | null>(null);
  const [editing, setEditing] = useState<Editing | null>(null);
  const [sort, setSort] = useState<{ key: SortKey; dir: 'asc' | 'desc' } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const editorRowRef = useRef<HTMLTableRowElement>(null);
  const noticeTimer = useRef<number | null>(null);

  const flash = useCallback((text: string) => {
    setNotice(text);
    if (noticeTimer.current !== null) window.clearTimeout(noticeTimer.current);
    noticeTimer.current = window.setTimeout(() => {
      noticeTimer.current = null;
      setNotice(null);
    }, 1800);
  }, []);

  useEffect(
    () => () => {
      if (noticeTimer.current !== null) window.clearTimeout(noticeTimer.current);
    },
    [],
  );

  useEffect(() => {
    if (editing || draft) {
      editorRowRef.current?.scrollIntoView({ block: 'nearest' });
    }
  }, [editing, draft]);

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
    const kw = q.trim().toLowerCase();
    const base = kw
      ? rows.filter((r) => r.pw.toLowerCase().includes(kw) || r.note.toLowerCase().includes(kw))
      : rows;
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
    setEditing(null);
    setDraft({ secret: '', note: '' });
  };

  const commitDraft = async () => {
    if (!draft) return;
    const secret = draft.secret.trim();
    const note = draft.note.trim();
    if (!secret) {
      setErr('密码不能为空');
      return;
    }
    setErr(null);
    if (!live) {
      setRows((list) => [{ pw: secret, note, hits: 0, last: '', added: '今天' }, ...list]);
      setDraft(null);
      setSel(0);
      return;
    }
    try {
      await api.addPassword(secret, note);
      await load();
      setDraft(null);
      setSel(0);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  };

  const openEdit = (target?: Row) => {
    const row = target ?? filtered[sel];
    if (!row) return;
    setErr(null);
    setDraft(null);
    setEditing({ row, secret: row.pw, note: row.note });
  };

  const saveEdit = async () => {
    if (!editing) return;
    const secret = editing.secret.trim();
    const note = editing.note.trim();
    if (!secret) {
      setErr('密码不能为空');
      return;
    }
    setErr(null);
    if (!live) {
      setRows((list) =>
        list.map((r) => (r.pw === editing.row.pw ? { ...r, pw: secret, note } : r)),
      );
      setEditing(null);
      return;
    }
    try {
      await api.updatePassword(editing.row.id ?? editing.row.pw, {
        secret,
        note,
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
      flash(`已导入 ${parsed.length} 条`);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  };

  const isEditingRow = (r: Row) =>
    editing !== null && (editing.row.id ? editing.row.id === r.id : editing.row.pw === r.pw);

  const selectedRow = filtered[sel];

  return (
    <>
      <div className="modal-head">
        <h3>密码库</h3>
        <button className="x" onClick={onClose} aria-label="关闭">
          ×
        </button>
      </div>

      <div className="mbody pw-body" style={{ padding: '0 0 14px' }}>
        <div className="db-bar">
          <input
            type="text"
            className="search"
            placeholder="搜索密码或备注…"
            value={q}
            onChange={(e) => {
              setQ(e.target.value);
              setSel(0);
            }}
          />
          {notice && <span className="db-notice">{notice}</span>}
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
              <tr ref={editorRowRef} className="pw-inline-row">
                <td colSpan={5}>
                  <div className="pw-inline">
                    <span className="pw-tag">新增</span>
                    <input
                      type="text"
                      className="pw-in mono"
                      autoFocus
                      placeholder="输入或粘贴密码"
                      value={draft.secret}
                      onChange={(e) => setDraft({ ...draft, secret: e.target.value })}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') void commitDraft();
                        if (e.key === 'Escape') {
                          e.preventDefault();
                          e.stopPropagation();
                          setDraft(null);
                          setErr(null);
                        }
                      }}
                    />
                    <input
                      type="text"
                      className="pw-in note"
                      placeholder="备注（可选）"
                      value={draft.note}
                      onChange={(e) => setDraft({ ...draft, note: e.target.value })}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') void commitDraft();
                        if (e.key === 'Escape') {
                          e.preventDefault();
                          e.stopPropagation();
                          setDraft(null);
                          setErr(null);
                        }
                      }}
                    />
                    <div className="pw-inline-acts">
                      <button
                        className="btn sm"
                        onClick={() => {
                          setDraft(null);
                          setErr(null);
                        }}
                      >
                        取消
                      </button>
                      <button className="btn sm primary" onClick={() => void commitDraft()}>
                        添加
                      </button>
                    </div>
                  </div>
                </td>
              </tr>
            )}
            {filtered.map((r, i) =>
              isEditingRow(r) && editing ? (
                <tr key={r.id ?? r.pw} ref={editorRowRef} className="pw-inline-row">
                  <td colSpan={5}>
                    <div className="pw-inline">
                      <span className="pw-tag">编辑</span>
                      <input
                        type="text"
                        className="pw-in mono"
                        autoFocus
                        placeholder="输入或粘贴密码"
                        value={editing.secret}
                        onChange={(e) => setEditing({ ...editing, secret: e.target.value })}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter') void saveEdit();
                          if (e.key === 'Escape') {
                            e.preventDefault();
                            e.stopPropagation();
                            setEditing(null);
                            setErr(null);
                          }
                        }}
                      />
                      <input
                        type="text"
                        className="pw-in note"
                        placeholder="备注（可选）"
                        value={editing.note}
                        onChange={(e) => setEditing({ ...editing, note: e.target.value })}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter') void saveEdit();
                          if (e.key === 'Escape') {
                            e.preventDefault();
                            e.stopPropagation();
                            setEditing(null);
                            setErr(null);
                          }
                        }}
                      />
                      <div className="pw-inline-acts">
                        <button
                          className="btn sm"
                          onClick={() => {
                            setEditing(null);
                            setErr(null);
                          }}
                        >
                          取消
                        </button>
                        <button className="btn sm primary" onClick={() => void saveEdit()}>
                          保存
                        </button>
                      </div>
                    </div>
                  </td>
                </tr>
              ) : (
                <tr
                  key={r.id ?? r.pw}
                  className={i === sel ? 'sel' : ''}
                  onClick={() => setSel(i)}
                  onDoubleClick={() => {
                    void navigator.clipboard?.writeText(r.pw);
                    flash('已复制密码');
                  }}
                >
                  <td className="mono" title={r.pw}>{r.pw}</td>
                  <td className="note" title={r.note}>{r.note || <span className="pw-dash">—</span>}</td>
                  <td>{r.hits}</td>
                  <td>{fmtLast(r.last)}</td>
                  <td>{r.added}</td>
                </tr>
              ),
            )}
            {filtered.length === 0 && draft === null && (
              <tr>
                <td colSpan={5} style={{ height: 60, textAlign: 'center', color: '#6b7480' }}>
                  {q ? '没有匹配的密码' : '还没有保存的密码'}
                </td>
              </tr>
            )}
          </tbody>
        </table>

        {err && <div className="pw-err">{err}</div>}

        <p className="db-note">
          密码以明文保存在本地文件，双击行可复制；只有实际用库里的密码解压成功才计一次命中。
        </p>
      </div>

      <div className="modal-foot">
        <button className="btn sm" onClick={openAdd}>
          ＋ 添加
        </button>
        <button className="btn sm" disabled={!selectedRow} onClick={() => openEdit()}>
          编辑
        </button>
        <button className="btn sm" disabled={!selectedRow} onClick={() => void removeOne()}>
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
