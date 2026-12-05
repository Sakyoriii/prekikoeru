import { useEffect, useRef, useState } from 'react';
import { DEFAULT_SETTINGS } from '../../types';
import type { FillMode, Rule, SettingsPage, SettingsValues } from '../../types';
import AboutPage from './AboutPage';

/** 与 core/config.py 的 PARALLEL_OFF_MB 一致：平均阈值到这个值即总开关关闭。 */
const PARALLEL_OFF_MB = 1_000_000;

export interface SettingsModalProps {
  page: SettingsPage;
  onPage: (p: SettingsPage) => void;
  onClose: () => void;
  values: SettingsValues;
  onChange: (patch: Partial<SettingsValues>) => void;
  fillMode: FillMode;
  onFillMode: (m: FillMode) => void;
  /** 点「保存」时把整份草稿交给上层（REST 的 PUT /api/settings）。 */
  onSave: () => void | Promise<void>;
  /** 导入/导出整份设置（外壳里走文件对话框，浏览器里走下载/上传）。 */
  onImport: () => void | Promise<void>;
  onExport: () => void | Promise<void>;
  onBrowse: (kind: 'output' | 'recycle' | 'sevenzip') => void | Promise<void>;
  /** 保存/校验前的检查：返回 errors（拦保存）和 warnings（二次确认）。 */
  onValidate: () => Promise<{ errors: string[]; warnings: string[] }>;
  /** 是否已连上引擎；「关于」页据此读取真实版本和运行信息。 */
  live: boolean;
  /** 外壳是否支持打开本地路径（pywebview）；普通浏览器里为 false。 */
  canOpenPath: boolean;
  onOpenPath: (path: string) => void;
}

const NAV: { id: SettingsPage; name: string; tip: string }[] = [
  { id: 'basic', name: '基本', tip: '输出目录、回收站、删除策略。' },
  { id: 'extract', name: '解压', tip: '7z 路径、并行、超时、隐写。' },
  { id: 'filter', name: '过滤', tip: '前置/后置过滤规则和正则测试器。' },
  { id: 'rename', name: '重命名', tip: '模板、语言优先级、标签规则、封面图标和实时预览。' },
  { id: 'network', name: '网络', tip: 'DLsite 语言、代理、限速、重试、缓存。' },
  { id: 'advanced', name: '高级', tip: '黑名单、主题、日志、自动下一批。' },
  { id: 'about', name: '关于', tip: '版本、运行环境、开源许可与致谢。' },
];

/* ---------- 小零件 ---------- */

function Row({ label, hint, children }: { label?: string; hint?: string; children: React.ReactNode }) {
  return (
    <div className="field" data-hint={hint}>
      {label ? <label>{label}</label> : null}
      {children}
    </div>
  );
}

function Chk({
  hint,
  checked,
  onChange,
  children,
}: {
  hint?: string;
  checked: boolean;
  onChange: (v: boolean) => void;
  children: React.ReactNode;
}) {
  return (
    <label className="chk" data-hint={hint}>
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} />
      {children}
    </label>
  );
}

function Select({
  value,
  onChange,
  options,
}: {
  value: string;
  onChange: (v: string) => void;
  options: [string, string][];
}) {
  return (
    <select value={value} onChange={(e) => onChange(e.target.value)}>
      {options.map(([label, v]) => (
        <option key={v} value={v}>
          {label}
        </option>
      ))}
    </select>
  );
}

/* ---------- 过滤规则表 ---------- */

function RuleTable({
  title,
  note,
  rules,
  onChange,
  hint,
}: {
  title: string;
  note: string;
  rules: Rule[];
  onChange: (r: Rule[]) => void;
  hint: string;
}) {
  const set = (i: number, patch: Partial<Rule>) =>
    onChange(rules.map((r, k) => (k === i ? { ...r, ...patch } : r)));

  return (
    <>
      <p className="pg-title" data-hint={hint} style={{ marginTop: 12 }}>
        {title} <span style={{ fontWeight: 400, color: '#8a929e' }}>{note}</span>
      </p>
      <div className="rules">
        <div className="rules-head">
          <span>启用</span>
          <span>正则</span>
          <span>说明</span>
          <span />
        </div>
        {rules.length === 0 && <div className="rules-empty">还没有规则</div>}
        {rules.map((r, i) => (
          <div className="rule" key={i}>
            <span>
              <input type="checkbox" checked={r.on} onChange={(e) => set(i, { on: e.target.checked })} />
            </span>
            <input
              className="mono"
              type="text"
              value={r.re}
              placeholder="\\.(txt|nfo)$"
              onChange={(e) => set(i, { re: e.target.value })}
            />
            <input
              type="text"
              value={r.note}
              placeholder="说明"
              onChange={(e) => set(i, { note: e.target.value })}
            />
            <button className="rowx" title="删除这条" onClick={() => onChange(rules.filter((_, k) => k !== i))}>
              ×
            </button>
          </div>
        ))}
      </div>
      <button
        className="btn sm"
        style={{ marginBottom: 14 }}
        onClick={() => onChange([...rules, { on: true, re: '', note: '' }])}
      >
        添加规则
      </button>
    </>
  );
}

/* ---------- 重命名预览 ---------- */

function previewName(v: SettingsValues): string {
  const cv = v.cvLeft + ['あ', 'い'].join(', ') + v.cvRight;
  const dict: Record<string, string> = {
    rjcode: 'RJ123456',
    maker_id: 'RG01234',
    maker_name: 'サークル例',
    work_name: 'サンプル作品',
    release_date: '2024-05-17',
    cv_list: cv,
    tags: 'ASMR, 添い寝',
  };
  return v.template.replace(/\{(\w+)\}/g, (m, k: string) => (k in dict ? dict[k] : m));
}

/* ---------- 六个页面 ---------- */

function PageBody({
  page,
  v,
  set,
  fillMode,
  onFillMode,
  onBrowse,
}: {
  page: SettingsPage;
  v: SettingsValues;
  set: (patch: Partial<SettingsValues>) => void;
  fillMode: FillMode;
  onFillMode: (m: FillMode) => void;
  onBrowse: (kind: 'output' | 'recycle' | 'sevenzip') => void | Promise<void>;
}) {
  const parallelOn = v.avgFileMb < PARALLEL_OFF_MB;
  // 记住关闭前的自定义阈值，重新打开时恢复，而不是硬写回 4MB。
  const lastAvg = useRef(parallelOn ? v.avgFileMb : 4);
  useEffect(() => {
    if (parallelOn) lastAvg.current = v.avgFileMb;
  }, [parallelOn, v.avgFileMb]);

  switch (page) {
    case 'basic':
      return (
        <>
          <p className="pg-title">基本</p>
          <p className="pg-desc">输出根目录、回收站和删除策略。输出目录是解压结果的落点。</p>
          <Row label="输出目录" hint="解压文件输出路径。主界面和这里是同一配置，改完立即生效。">
            <input type="text" value={v.output} onChange={(e) => set({ output: e.target.value })} />
            <button className="btn sm" onClick={() => void onBrowse('output')}>
              浏览…
            </button>
          </Row>
          <Row
            label="回收站目录"
            hint="假装删除用的回收站；删除只移动到这里，移动失败不会回退硬删。和输出目录在同一分区时只是改名（几乎不读写数据），跨分区会复制文件，明显拖慢解压。"
          >
            <input type="text" value={v.recycle} onChange={(e) => set({ recycle: e.target.value })} />
            <button className="btn sm" onClick={() => void onBrowse('recycle')}>
              浏览…
            </button>
          </Row>
          <Row label="删除策略" hint="逻辑删除=移到回收站；永久删除不可恢复；保留=不删任何文件。">
            <Select
              value={v.deletionMode}
              onChange={(x) => set({ deletionMode: x as SettingsValues['deletionMode'] })}
              options={[
                ['逻辑删除（移到回收站）', 'recycle'],
                ['永久删除', 'permanent'],
                ['保留文件', 'keep'],
              ]}
            />
          </Row>
          <Chk
            checked={v.afterExtract}
            onChange={(x) => set({ afterExtract: x })}
            hint="解压完成后是否自动删除原压缩包；建议先确认输出无误。"
          >
            解压完成后删除原压缩包
          </Chk>
          <Chk
            checked={v.afterInner}
            onChange={(x) => set({ afterInner: x })}
            hint="合并分卷/处理内层包后是否自动删除中间产物。"
          >
            内层包处理完成后删除
          </Chk>
        </>
      );

    case 'extract':
      return (
        <>
          <p className="pg-title">解压</p>
          <p className="pg-desc">7z 调用方式、并行策略、超时与隐写文件处理。</p>
          <Row label="7z 路径" hint="7z.exe 路径；auto 会依次探测 PATH、注册表、Program Files、程序目录 tools/7z。">
            <input type="text" value={v.sevenzip} onChange={(e) => set({ sevenzip: e.target.value })} />
            <button className="btn sm" onClick={() => void onBrowse('sevenzip')}>
              浏览…
            </button>
          </Row>
          <Row label="并行解压数" hint="单个包内最多同时起几个 7z（P 的上限之一）；实际 P 还受条目数、分类上限和全局 M 限制。">
            <input
              type="number"
              min={1}
              max={32}
              value={v.parallel}
              onChange={(e) => set({ parallel: Number(e.target.value) })}
            />
          </Row>
          <Row label="解压策略" hint="auto 按包结构和并行阈值自动选择；single 单进程；parallel 强制并行。">
            <Select
              value={v.strategy}
              onChange={(x) => set({ strategy: x as SettingsValues['strategy'] })}
              options={[
                ['自动', 'auto'],
                ['单进程', 'single'],
                ['并行', 'parallel'],
              ]}
            />
          </Row>
          <Row label="文件名编码" hint="压缩包内文件名编码：auto 先按系统代码页，疑似乱码再用 Shift-JIS；shift_jis 强制 932（老 ZIP 常用）。">
            <Select
              value={v.encoding}
              onChange={(x) => set({ encoding: x as SettingsValues['encoding'] })}
              options={[
                ['自动', 'auto'],
                ['UTF-8', 'utf-8'],
                ['Shift-JIS', 'shift_jis'],
              ]}
            />
          </Row>
          <Row label="探测超时" hint="7z 列目录探测的总超时。">
            <span className="numwrap">
              <input
                type="number"
                min={1}
                max={3600}
                value={v.probeTimeout}
                onChange={(e) => set({ probeTimeout: Number(e.target.value) })}
              />
            <i className="suffix">秒</i></span>
          </Row>
          <Row label="无输出超时" hint="解压过程中连续无输出多久判定超时/卡死。">
            <span className="numwrap">
              <input
                type="number"
                min={1}
                max={86400}
                value={v.noOutputTimeout}
                onChange={(e) => set({ noOutputTimeout: Number(e.target.value) })}
              />
            <i className="suffix">秒</i></span>
          </Row>
          <Chk
            checked={parallelOn}
            onChange={(on) => set({ avgFileMb: on ? lastAvg.current || 4 : PARALLEL_OFF_MB })}
            hint="总开关。关闭后所有包只起 1 个 7z（等价于把平均阈值设为 1000000MB）；MT 包仍由 7z 自己决定内部线程数。"
          >
            并行解压（按条目拆分）
          </Chk>
          <Row
            label="平均条目大小阈值"
            hint="条目数 ≥ 4 且平均条目大小 ≥ 该值，才会拆成多个 7z；4MB 适合 SSD/NVMe，HDD 建议 16–25MB。"
          >
            <span className="numwrap">
              <input
                type="number"
                min={0}
                step={0.1}
                disabled={!parallelOn}
                placeholder="已关闭"
                value={parallelOn ? v.avgFileMb : ''}
                onChange={(e) => set({ avgFileMb: Number(e.target.value) })}
              />
            <i className="suffix">MB</i></span>
          </Row>
          <Chk
            checked={v.parallelEncrypted}
            onChange={(x) => set({ parallelEncrypted: x })}
            hint="密码校验通过后，加密 ZIP 也按条目拆分；密码错误时仍会在第一个条目上失败。"
          >
            加密包也按条目并行
          </Chk>
          <Row label="任务并发 N" hint="同时在途的顶层任务数；默认 2，改后需重启。">
            <input
              type="number"
              min={1}
              max={8}
              value={v.taskWorkers}
              onChange={(e) => set({ taskWorkers: Number(e.target.value) })}
            />
          </Row>
          <Row label="全局 7z 上限 M" hint="所有任务加起来的 7z 进程上限；默认 6，改后需重启。">
            <input
              type="number"
              min={1}
              max={16}
              value={v.globalLimit}
              onChange={(e) => set({ globalLimit: Number(e.target.value) })}
            />
          </Row>
          <Chk
            checked={v.classification}
            onChange={(x) => set({ classification: x })}
            hint="按包结构分 MT/ST/IO：MT 独占、ST/IO 共享 N；关闭后退回旧的阈值并行策略。"
          >
            按包结构分类解压
          </Chk>
          <Chk
            checked={v.mtExclusive}
            onChange={(x) => set({ mtExclusive: x })}
            hint="MT 包同时只允许一个 7z，避免多线程 7z 互相抢核。"
          >
            MT 包独占解压
          </Chk>
          <Row label="ST 并行上限 p_st" hint="ST-non-solid 的 P 上限（默认 6，公平预设 3）；实际 P 仍取决于 V2 阈值，小文件保持 1。">
            <input
              type="number"
              min={1}
              max={6}
              value={v.stParallel}
              onChange={(e) => set({ stParallel: Number(e.target.value) })}
            />
          </Row>
          <Row label="IO 并行上限 p_io" hint="Copy/Store 的 P 上限（默认 6，公平预设 3，HDD 建议 1）；小文件保持 1。">
            <input
              type="number"
              min={1}
              max={6}
              value={v.ioParallel}
              onChange={(e) => set({ ioParallel: Number(e.target.value) })}
            />
          </Row>
          <Row label="MT 的 -mmt" hint="default 交给 7z 自己选；也可填 1–16。">
            <input
              type="text"
              value={v.mmtMt}
              placeholder="default"
              onChange={(e) => set({ mmtMt: e.target.value })}
            />
          </Row>
          <Row label="ST/IO 的 -mmt" hint="default 沿用 V2；保守预设填 1（分类误判时的安全绳）。">
            <input
              type="text"
              value={v.mmtSt}
              placeholder="default"
              onChange={(e) => set({ mmtSt: e.target.value })}
            />
          </Row>
          <Chk
            checked={v.stego}
            onChange={(x) => set({ stego: x })}
            hint="启用 mp4/mkv 隐写文件处理（实验性，7z -t#）。"
          >
            启用隐写文件处理
          </Chk>
          <Row label="隐写扩展名" hint="隐写处理扩展名，空格或逗号分隔。">
            <input type="text" value={v.stegoExt} onChange={(e) => set({ stegoExt: e.target.value })} />
          </Row>
        </>
      );

    case 'filter':
      return (
        <>
          <p className="pg-title">过滤</p>
          <p className="pg-desc">按相对路径匹配，忽略大小写。前置过滤在解压前跳过条目（不落盘）；去套娃要求根层只有一个目录，macOS 元数据（__MACOSX/.DS_Store）没拦住就会留下外层文件夹，后置过滤补不回来。</p>
          <Chk
            checked={v.filterDirs}
            onChange={(x) => set({ filterDirs: x })}
            hint="过滤规则是否也匹配目录；关闭后只匹配文件。"
          >
            过滤规则也匹配目录
          </Chk>
          <Row label="匹配范围" hint="relative 用相对路径匹配；name 只匹配文件/文件夹名。">
            <Select
              value={v.filterMatch}
              onChange={(x) => set({ filterMatch: x as 'relative' | 'name' })}
              options={[
                ['相对路径', 'relative'],
                ['仅名称', 'name'],
              ]}
            />
          </Row>
          <RuleTable
            title="前置过滤（解压前跳过，不落盘）"
            note=""
            hint="前置过滤：解压前跳过命中条目；也会影响去套娃能否拍平外层目录。"
            rules={v.preRules}
            onChange={(r) => set({ preRules: r })}
          />
          <RuleTable
            title="后置过滤（解压后清理，命中后按删除策略处理）"
            note=""
            hint="后置过滤：解压后按相对路径清理，命中后按删除策略处理。"
            rules={v.postRules}
            onChange={(r) => set({ postRules: r })}
          />
          <Tester />
        </>
      );

    case 'rename':
      return (
        <>
          <p className="pg-title">重命名</p>
          <p className="pg-desc">
            只改输出文件夹名，不动压缩包内容。模板和语言优先级决定最终目录名，下方预览会实时显示结果；未知变量会在保存时被拦截。
          </p>
          <Row
            label="模板"
            hint="重命名模板。可用：{rjcode} {maker_id} {maker_name} {work_name} {release_date} {cv_list} {tags}。"
          >
            <input type="text" value={v.template} onChange={(e) => set({ template: e.target.value })} />
          </Row>
          <Row label="预览" hint="按当前模板生成的样例文件夹名，改动即时生效。">
            <span className="preview-inline">{previewName(v)}</span>
          </Row>
          <Row label="日期格式" hint="日期格式（strftime），仅在模板使用不带格式的 {release_date} 时生效。">
            <input type="text" value={v.dateFormat} onChange={(e) => set({ dateFormat: e.target.value })} />
          </Row>
          <Row label="分隔符" hint="模板中列表变量转字符串时使用的分隔符。">
            <input type="text" value={v.delimiter} onChange={(e) => set({ delimiter: e.target.value })} />
          </Row>
          <Row label="CV 左括号" hint="CV 列表左侧括号/前缀。">
            <input type="text" value={v.cvLeft} onChange={(e) => set({ cvLeft: e.target.value })} />
          </Row>
          <Row label="CV 右括号" hint="CV 列表右侧括号/后缀。">
            <input type="text" value={v.cvRight} onChange={(e) => set({ cvRight: e.target.value })} />
          </Row>
          <Chk
            checked={v.excludeBracketed}
            onChange={(x) => set({ excludeBracketed: x })}
            hint="移除作品名中【】里的促销、语言、设备等标记。"
          >
            移除作品名中的【】促销/语言/设备标记
          </Chk>
          <Chk
            checked={v.fullwidth}
            onChange={(x) => set({ fullwidth: x })}
            hint="文件名非法字符转全角；关闭时直接移除。"
          >
            非法字符转全角（否则移除）
          </Chk>
          <Chk
            checked={v.makeIcon}
            onChange={(x) => set({ makeIcon: x })}
            hint="下载作品封面并设为文件夹图标；失败只记 warning，不阻断改名。"
          >
            下载封面并设置文件夹图标
          </Chk>
          <Chk
            checked={v.removeJpg}
            onChange={(x) => set({ removeJpg: x })}
            hint="生成图标后删除下载的 cover.jpg。"
          >
            生成图标后删除 cover.jpg
          </Chk>
          <Row label="标签数量上限" hint="标签数量上限；0 表示不限制。">
            <input
              type="number"
              min={0}
              max={100}
              value={v.tagsMax}
              onChange={(e) => set({ tagsMax: Number(e.target.value) })}
            />
          </Row>
          <Row label="作品目录扫描深度" hint="扫描含 RJ 号作品目录的最大深度；0 只检查根目录。">
            <input
              type="number"
              min={0}
              max={10}
              value={v.scanDepth}
              onChange={(e) => set({ scanDepth: Number(e.target.value) })}
            />
          </Row>
          <Chk
            checked={v.separateForeignInner}
            onChange={(x) => set({ separateForeignInner: x })}
            hint="默认拍平：内层包 RJ 和父作品不同也合并进父目录；开启后按内层包自己的 RJ 改名成子目录。"
          >
            内层包是另一个作品时单独建子目录
          </Chk>
          <Row
            label="标题语言优先级"
            hint="多语言标题优先级，逗号分隔；留空/找不到就使用原始版本，仅支持 ja_jp/zh_cn/zh_tw。"
          >
            <input type="text" value={v.titleOrder} onChange={(e) => set({ titleOrder: e.target.value })} />
          </Row>
          <Row label="RJ 号语言优先级" hint="多语言 RJ 号优先级，逗号分隔；留空使用原始版本。">
            <input type="text" value={v.rjOrder} onChange={(e) => set({ rjOrder: e.target.value })} />
          </Row>
          <Row label="标签排序/替换" hint="标签排序/替换：每行一个标签，或 原标签 => 新标签。">
            <textarea
              className="ta"
              rows={3}
              spellCheck={false}
              value={v.tagsOrder}
              placeholder="每行一个：标签  或  原标签 => 新标签"
              onChange={(e) => set({ tagsOrder: e.target.value })}
            />
          </Row>
        </>
      );

    case 'network':
      return (
        <>
          <p className="pg-title">网络</p>
          <p className="pg-desc">DLsite 元数据请求：语言、代理、超时、限速和缓存。</p>
          <Row label="元数据语言" hint="DLsite 元数据语言。">
            <Select
              value={v.locale}
              onChange={(x) => set({ locale: x })}
              options={[
                ['日语', 'ja_jp'],
                ['简体中文', 'zh_cn'],
                ['繁体中文', 'zh_tw'],
                ['英语', 'en_us'],
              ]}
            />
          </Row>
          <Row label="代理" hint="system 跟随系统；none 直连；或填 http://host:port。">
            <input type="text" value={v.proxy} onChange={(e) => set({ proxy: e.target.value })} />
          </Row>
          <Row label="连接超时" hint="DLsite 请求连接超时。">
            <span className="numwrap">
              <input
                type="number"
                min={1}
                max={300}
                value={v.connectTimeout}
                onChange={(e) => set({ connectTimeout: Number(e.target.value) })}
              />
            <i className="suffix">秒</i></span>
          </Row>
          <Row label="读取超时" hint="DLsite 请求读取超时。">
            <span className="numwrap">
              <input
                type="number"
                min={1}
                max={600}
                value={v.readTimeout}
                onChange={(e) => set({ readTimeout: Number(e.target.value) })}
              />
            <i className="suffix">秒</i></span>
          </Row>
          <Row label="请求最小间隔" hint="两次 DLsite 请求之间的最小间隔，避免触发限流。">
            <span className="numwrap">
              <input
                type="number"
                min={0}
                max={60}
                step={0.1}
                value={v.sleepInterval}
                onChange={(e) => set({ sleepInterval: Number(e.target.value) })}
              />
            <i className="suffix">秒</i></span>
          </Row>
          <Row label="重试次数" hint="失败重试次数；使用指数退避。">
            <input
              type="number"
              min={0}
              max={10}
              value={v.retry}
              onChange={(e) => set({ retry: Number(e.target.value) })}
            />
          </Row>
          <Row label="缓存有效期" hint="元数据缓存天数；0 表示不缓存。">
            <input
              type="number"
              min={0}
              max={3650}
              value={v.cacheTtl}
              onChange={(e) => set({ cacheTtl: Number(e.target.value) })}
            />
            {' 天'}
          </Row>
        </>
      );

    case 'advanced':
      return (
        <>
          <p className="pg-title">高级</p>
          <p className="pg-desc">黑名单和队列进度画法；v2 未实现的旧版兼容项已隐藏。</p>
          <Row label="黑名单扩展名" hint="黑名单扩展名，逗号或空格分隔。">
            <input type="text" value={v.blacklist} onChange={(e) => set({ blacklist: e.target.value })} />
          </Row>
          <Row label="进度显示" hint="队列里进度的画法：整行从左往右填充，或者只在行底画一条进度线。">
            <select value={fillMode} onChange={(e) => onFillMode(e.target.value as FillMode)}>
              <option value="row">整行填充</option>
              <option value="strip">行底进度条</option>
            </select>
          </Row>
        </>
      );

    default:
      return null;
  }
}

/* ---------- 正则测试器 ---------- */

function Tester() {
  const [re, setRe] = useState('');
  const [sample, setSample] = useState('');
  let text = '输入样例路径后即时匹配';
  let ok = false;
  if (re.trim()) {
    try {
      const rx = new RegExp(re, 'i');
      if (sample.trim()) {
        ok = rx.test(sample);
        text = ok ? '匹配' : '不匹配';
      }
    } catch {
      text = '正则语法错误';
    }
  } else if (sample.trim()) {
    text = '先填正则表达式';
  }

  return (
    <div className="tester">
      <p className="pg-title" style={{ marginBottom: 8 }}>
        正则测试器
      </p>
      <Row label="正则" hint="正则表达式，匹配相对路径；忽略大小写。">
        <input type="text" value={re} placeholder="\\.(txt|nfo)$" onChange={(e) => setRe(e.target.value)} />
      </Row>
      <Row label="样例路径" hint="用于测试的样例相对路径，例如 sub/track.wav。">
        <input
          type="text"
          value={sample}
          placeholder="相对路径，如 sub/track.wav"
          onChange={(e) => setSample(e.target.value)}
        />
      </Row>
      <Row label="结果">
        <span className={ok ? 'test-ok' : 'test-no'}>{text}</span>
      </Row>
    </div>
  );
}

/* ---------- 外壳 ---------- */

export default function SettingsModal({
  page,
  onPage,
  onClose,
  values,
  onChange,
  fillMode,
  onFillMode,
  onSave,
  onImport,
  onExport,
  onBrowse,
  onValidate,
  live,
  canOpenPath,
  onOpenPath,
}: SettingsModalProps) {
  const [hint, setHint] = useState('');
  const [check, setCheck] = useState<{ errors: string[]; warnings: string[] } | null>(null);
  const [busy, setBusy] = useState(false);

  // 切页后鼠标没动，会残留上一页的提示；换页就清掉。
  useEffect(() => setHint(''), [page]);

  const runValidate = async () => {
    setBusy(true);
    try {
      setCheck(await onValidate());
    } finally {
      setBusy(false);
    }
  };

  const handleSave = async () => {
    if (busy) return;
    setBusy(true);
    try {
      const result = await onValidate();
      if (result.errors.length || result.warnings.length) {
        setCheck(result);
        return;
      }
      await onSave();
    } finally {
      setBusy(false);
    }
  };

  const confirmSave = async () => {
    if (busy) return;
    setBusy(true);
    try {
      await onSave();
    } finally {
      setBusy(false);
    }
  };

  const onOver = (e: React.MouseEvent) => {
    const el = (e.target as HTMLElement).closest('[data-hint]');
    setHint(el?.getAttribute('data-hint') ?? '');
  };

  return (
    <>
      <div className="modal-head">
        <h3>设置</h3>
        <button className="x" onClick={onClose} aria-label="关闭">
          ×
        </button>
      </div>
      <div className="modal-main" onMouseOver={onOver} onMouseLeave={() => setHint('')}>
        <nav className="mnav">
          {NAV.map((p) => (
            <button
              key={p.id}
              className={p.id === page ? 'on' : ''}
              data-hint={p.tip}
              onClick={() => onPage(p.id)}
            >
              {p.name}
            </button>
          ))}
        </nav>
        <div className="mbody" key={page}>
          {page === 'about' ? (
            <AboutPage live={live} canOpenPath={canOpenPath} onOpenPath={onOpenPath} />
          ) : (
            <PageBody
              page={page}
              v={values}
              set={onChange}
              fillMode={fillMode}
              onFillMode={onFillMode}
              onBrowse={onBrowse}
            />
          )}
        </div>
      </div>
      <div className="hintbar">
        <i>i</i>
        <span>
          {page === 'about'
            ? '只读信息页；不会改动当前设置草稿。'
            : hint || '把鼠标停在任意一项上，这里显示它的说明'}
        </span>
      </div>
      {page !== 'about' && check && (
        <div className={check.errors.length ? 'setcheck err' : 'setcheck'}>
          <b>{check.errors.length ? '校验未通过' : '保存前确认'}</b>
          <ul>
            {[...check.errors, ...check.warnings].map((line, i) => (
              <li key={i}>{line}</li>
            ))}
          </ul>
          <div className="acts">
            {check.errors.length ? (
              <button className="btn sm" onClick={() => setCheck(null)}>
                知道了
              </button>
            ) : (
              <>
                <button className="btn sm" onClick={() => setCheck(null)}>
                  返回修改
                </button>
                <button
                  className="btn sm primary"
                  disabled={busy}
                  onClick={() => void confirmSave()}
                >
                  仍然保存
                </button>
              </>
            )}
          </div>
        </div>
      )}
      <div className="modal-foot">
        {page === 'about' ? (
          <>
            {/* 关于页只读：不提供保存/校验/恢复默认，避免误改看不到的设置草稿。 */}
            <div className="grow" />
            <button className="btn sm" onClick={onClose}>
              关闭
            </button>
          </>
        ) : (
          <>
            <button
              className="btn sm"
              onClick={() => {
                if (window.confirm('恢复默认会覆盖当前草稿，确定？'))
                  onChange({ ...DEFAULT_SETTINGS });
              }}
            >
              恢复默认
            </button>
            <button className="btn sm" disabled={busy} onClick={() => void runValidate()}>
              校验
            </button>
            <button className="btn sm" onClick={() => void onImport()}>
              导入…
            </button>
            <button className="btn sm" onClick={() => void onExport()}>
              导出…
            </button>
            <div className="grow" />
            <button className="btn sm" onClick={onClose}>
              取消
            </button>
            <button className="btn sm primary" disabled={busy} onClick={() => void handleSave()}>
              保存
            </button>
          </>
        )}
      </div>
    </>
  );
}
