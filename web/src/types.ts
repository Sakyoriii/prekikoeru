export type TaskState =
  | 'running'
  | 'queued'
  | 'done'
  | 'failed'
  | 'password'
  | 'attention'
  | 'skipped';

export interface Task {
  /** 引擎里的任务 id；样例数据没有，用 rj 顶替 */
  id?: string;
  rj: string;
  title: string;
  /** GB */
  size: number;
  state: TaskState;
  /** 0-100 */
  p: number;
  t: string;
  stage: string;
  /** 7z 子进程真实写盘速度（MB/s），0 表示未采样 */
  speedMbps: number;
  kids: Task[];
  open?: boolean;
  path?: string;
  /** 引擎错误码；PK-2003 = DLsite 没查到作品（待补 RJ），不是失败 */
  errorCode?: string;
  /** 文件名或手动补的 RJ 是否存在 */
  hasRj?: boolean;
  rjOverride?: string | null;
  /** 包内匹配到多个 RJ 时的候选 */
  rjCandidates?: string[];
}

export interface Rollup {
  p: number;
  state: TaskState;
  /** 子包里最坏的那个状态，父行用它传播 */
  worst: TaskState;
}

export type FillMode = 'row' | 'strip';

export type SettingsPage =
  | 'basic'
  | 'extract'
  | 'filter'
  | 'rename'
  | 'network'
  | 'advanced'
  | 'about';

export type ModalState =
  | { kind: 'settings'; page: SettingsPage }
  | { kind: 'passwords' }
  | { kind: 'tempPasswords' }
  | { kind: 'diagnostics' }
  | { kind: 'passwordPrompt'; taskId: string }
  | { kind: 'rjPrompt'; taskId: string; rj: string; candidates?: string[]; early?: boolean }
  | null;

/** 过滤规则：一条 = 启用 + 正则 + 说明 */
export interface Rule {
  on: boolean;
  re: string;
  note: string;
}

/**
 * 设置项。键名和 Qt 版 SettingsDialog 的控件一一对应，
 * 接引擎时由 settings.get()/settings.set() 直接读写，不再做一层映射。
 */
export interface SettingsValues {
  // 基本
  output: string;
  recycle: string;
  deletionMode: 'recycle' | 'permanent' | 'keep';
  afterExtract: boolean;
  afterInner: boolean;
  // 解压
  sevenzip: string;
  parallel: number;
  strategy: 'auto' | 'single' | 'parallel';
  encoding: 'auto' | 'utf-8' | 'shift_jis';
  probeTimeout: number;
  noOutputTimeout: number;
  /** 条目并行的平均大小阈值（MB）；1000000 = 并行总开关关闭 */
  avgFileMb: number;
  /** 已废弃：仅保留后端兼容，不再参与决策 */
  ratio: number;
  /** 已废弃：仅保留后端兼容，不再参与决策 */
  forceParallelMb: number;
  // V2.1 调度：N 个任务 worker、M 个全局 7z、MT/ST/IO 分类
  taskWorkers: number;
  globalLimit: number;
  /** 加密包在密码校验通过后也按条目并行 */
  parallelEncrypted: boolean;
  classification: boolean;
  mtExclusive: boolean;
  stParallel: number;
  ioParallel: number;
  mmtMt: string;
  mmtSt: string;
  stego: boolean;
  stegoExt: string;
  // 过滤
  filterDirs: boolean;
  filterMatch: 'relative' | 'name';
  preRules: Rule[];
  postRules: Rule[];
  // 重命名
  template: string;
  dateFormat: string;
  delimiter: string;
  cvLeft: string;
  cvRight: string;
  excludeBracketed: boolean;
  fullwidth: boolean;
  makeIcon: boolean;
  removeJpg: boolean;
  tagsMax: number;
  scanDepth: number;
  separateForeignInner: boolean;
  titleOrder: string;
  rjOrder: string;
  tagsOrder: string;
  // 网络
  locale: string;
  proxy: string;
  connectTimeout: number;
  readTimeout: number;
  sleepInterval: number;
  retry: number;
  cacheTtl: number;
  // 高级
  blacklist: string;
  theme: string;
  logLevel: string;
  autoNext: boolean;
}

/** 默认值取自 core/config.py，和 Qt 版一致 */
export const DEFAULT_SETTINGS: SettingsValues = {
  output: 'output',
  recycle: 'recycle',
  deletionMode: 'recycle',
  afterExtract: false,
  afterInner: true,
  sevenzip: 'auto',
  parallel: 6,
  strategy: 'auto',
  encoding: 'auto',
  probeTimeout: 60,
  noOutputTimeout: 600,
  avgFileMb: 4,
  ratio: 50,
  forceParallelMb: 200,
  taskWorkers: 2,
  globalLimit: 6,
  parallelEncrypted: true,
  classification: true,
  mtExclusive: true,
  stParallel: 6,
  ioParallel: 6,
  mmtMt: 'default',
  mmtSt: 'default',
  stego: true,
  stegoExt: 'mp4 mkv',
  filterDirs: true,
  filterMatch: 'relative',
  preRules: [],
  postRules: [],
  template: '[{rjcode}][{maker_name}] {work_name} {cv_list}',
  dateFormat: '%y%m%d',
  delimiter: ' ',
  cvLeft: '(CV ',
  cvRight: ')',
  excludeBracketed: true,
  fullwidth: false,
  makeIcon: true,
  removeJpg: true,
  tagsMax: 5,
  scanDepth: 2,
  separateForeignInner: false,
  titleOrder: 'ja_jp, zh_cn, zh_tw',
  rjOrder: 'ja_jp',
  tagsOrder: '',
  locale: 'zh_cn',
  proxy: 'system',
  connectTimeout: 10,
  readTimeout: 10,
  sleepInterval: 1,
  retry: 3,
  cacheTtl: 30,
  blacklist: 'epub, pptx',
  theme: 'system',
  logLevel: 'info',
  autoNext: true,
};

/** 仅演示用:没有引擎时让界面看起来像真的(值不落盘)。 */
export const SAMPLE_SETTINGS: SettingsValues = {
  ...DEFAULT_SETTINGS,
  output: 'H:\\音声\\入库\\2026-11',
  recycle: 'H:\\音声\\_回收站',
};
