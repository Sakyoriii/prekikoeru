/**
 * 引擎设置 ↔ 界面设置 的转换。
 *
 * 界面里为了好输入，把列表字段都当字符串（和 Qt 的 QLineEdit/QPlainTextEdit 一致）：
 *   - 逗号/空格分隔的：黑名单、隐写扩展名、标题语言优先级、RJ 语言优先级
 *   - 一行一条的：标签排序/替换（Ui 里是 textarea）
 * 引擎那边要的是数组，所以在 PUT 之前拆开、拿到 snapshot 之后拼回去。
 *
 * 拆分规则对齐 Qt 的 `_parse_list`（[,;\s]+）和 `_parse_tags_order`（按行）。
 */

import type { Rule, SettingsValues } from './types';

const SPLIT_LIST: Array<keyof SettingsValues> = [
  'stegoExt',
  'blacklist',
  'titleOrder',
  'rjOrder',
];

/**
 * 规则字段两边叫法不同：引擎是 {enabled, pattern, description}，
 * 界面里是 {on, re, note}。少了这层映射，过滤页会显示成一排空规则。
 */
function rulesFrom(raw: unknown): Rule[] | undefined {
  if (!Array.isArray(raw)) return undefined;
  return raw.map((item) => {
    const r = (item ?? {}) as Record<string, unknown>;
    return {
      on: r.enabled === undefined ? true : Boolean(r.enabled),
      re: String(r.pattern ?? ''),
      note: String(r.description ?? ''),
    };
  });
}

function rulesTo(rules: Rule[]): Array<Record<string, unknown>> {
  return rules
    .filter((r) => r.re.trim() !== '')
    .map((r) => ({ enabled: r.on, pattern: r.re, description: r.note }));
}

/** 引擎 → 界面：把数组拼成单行字符串。 */
export function fromPayload(payload: Record<string, unknown>): Partial<SettingsValues> {
  const out: Record<string, unknown> = { ...payload };
  for (const key of SPLIT_LIST) {
    const value = payload[key];
    if (Array.isArray(value)) out[key] = value.join(', ');
  }
  if (Array.isArray(payload.tagsOrder)) {
    // 嵌套对必须写成 "原标签 => 替换名"；直接 join('\n') 会变成 "原标签,替换名"。
    out.tagsOrder = (payload.tagsOrder as unknown[])
      .map((item) =>
        Array.isArray(item)
          ? `${String(item[0] ?? '')} => ${String(item[1] ?? '')}`
          : String(item),
      )
      .join('\n');
  }
  const pre = rulesFrom(payload.preRules);
  if (pre) out.preRules = pre;
  const post = rulesFrom(payload.postRules);
  if (post) out.postRules = post;
  return out as Partial<SettingsValues>;
}

/** 界面 → 引擎：把字符串拆成数组；只回传进过 patch 的字段。 */
export function toPayload(values: Partial<SettingsValues>): Record<string, unknown> {
  const out: Record<string, unknown> = { ...values };
  for (const key of SPLIT_LIST) {
    const value = values[key];
    if (typeof value === 'string') out[key] = splitList(value);
  }
  if (Array.isArray(values.preRules)) out.preRules = rulesTo(values.preRules);
  if (Array.isArray(values.postRules)) out.postRules = rulesTo(values.postRules);
  if (typeof values.tagsOrder === 'string') {
    out.tagsOrder = parseTagsOrder(values.tagsOrder);
  }
  return out;
}

function parseTagsOrder(text: string): Array<string | [string, string]> {
  const result: Array<string | [string, string]> = [];
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    if (!line) continue;
    if (line.includes('=>')) {
      const [source, replacement] = line.split('=>', 2).map((part) => part.trim());
      if (source) result.push([source, replacement ?? '']);
    } else {
      result.push(line);
    }
  }
  return result;
}

function splitList(text: string): string[] {
  return text
    .split(/[,;\s]+/)
    .map((part) => part.trim())
    .filter(Boolean);
}
