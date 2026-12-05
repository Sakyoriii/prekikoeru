import { useEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { api } from '../../api';
import type { AboutDto } from '../../api';

/**
 * 设置 → 关于：只读信息页。
 *
 * 版本号不写死在前端，统一取 /api/about（后端 prekikoeru.__version__）；
 * 数据目录 / 7-Zip 也只在引擎连上时展示，避免演示模式伪造运行环境。
 * 文案与致谢均来自 README.github.md 与 pyproject.toml。
 */

const REPO_URL = 'https://github.com/Sakyoriii/prekikoeru';
const LICENSE = 'MIT';

type LoadState = 'loading' | 'ready' | 'offline' | 'error';

interface AboutPageProps {
  live: boolean;
  canOpenPath: boolean;
  onOpenPath?: (path: string) => void;
}

async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* 没有剪贴板权限时走下面的兜底 */
  }
  try {
    const area = document.createElement('textarea');
    area.value = text;
    area.setAttribute('readonly', '');
    area.style.position = 'fixed';
    area.style.top = '0';
    area.style.opacity = '0';
    document.body.appendChild(area);
    try {
      area.select();
      return document.execCommand('copy');
    } finally {
      document.body.removeChild(area);
    }
  } catch {
    return false;
  }
}

function InfoRow({
  label,
  value,
  detail,
  copied = false,
  onCopy,
  onOpen,
}: {
  label: string;
  value: string | null;
  detail?: ReactNode;
  copied?: boolean;
  onCopy?: () => void;
  onOpen?: () => void;
}) {
  return (
    <div className="about-row">
      <span className="about-k">{label}</span>
      <span className={value ? 'about-v' : 'about-v none'} title={value ?? undefined}>
        {value ?? '—'}
        {value && detail ? <span className="about-detail"> · {detail}</span> : null}
      </span>
      <span className="about-acts">
        {value && onCopy ? (
          <button type="button" onClick={onCopy}>
            {copied ? '已复制' : '复制'}
          </button>
        ) : null}
        {value && onOpen ? (
          <button type="button" onClick={onOpen}>
            打开
          </button>
        ) : null}
      </span>
    </div>
  );
}

export default function AboutPage({ live, canOpenPath, onOpenPath }: AboutPageProps) {
  const [about, setAbout] = useState<AboutDto | null>(null);
  const [state, setState] = useState<LoadState>(live ? 'loading' : 'offline');
  const [copied, setCopied] = useState<string | null>(null);
  const copyTimer = useRef<number | null>(null);

  useEffect(() => {
    if (!live) {
      setAbout(null);
      setState('offline');
      return;
    }
    let alive = true;
    setState('loading');
    api
      .about()
      .then((data) => {
        if (!alive) return;
        setAbout(data);
        setState('ready');
      })
      .catch(() => {
        if (!alive) return;
        setAbout(null);
        setState('error');
      });
    return () => {
      alive = false;
    };
  }, [live]);

  useEffect(
    () => () => {
      if (copyTimer.current !== null) window.clearTimeout(copyTimer.current);
    },
    [],
  );

  const copy = (key: string, value: string) => {
    void copyText(value).then((ok) => {
      if (!ok) return;
      setCopied(key);
      if (copyTimer.current !== null) window.clearTimeout(copyTimer.current);
      copyTimer.current = window.setTimeout(() => setCopied(null), 1500);
    });
  };

  const version = about?.version ? `v${about.version}` : state === 'loading' ? '读取中…' : '—';
  const sevenZip = about?.sevenZip;
  const dataDir = about?.dataDir ?? null;
  const configPath = about?.configPath ?? null;
  const sevenZipPath = sevenZip?.path ?? null;
  const openDataDir =
    canOpenPath && dataDir && onOpenPath ? () => onOpenPath(dataDir) : undefined;

  return (
    <>
      <div className="about-hero">
        <div className="about-mark" aria-hidden="true">
          pk
        </div>
        <div className="about-id">
          <div className="about-name">
            <b>{about?.name ?? 'prekikoeru'}</b>
            <span className="about-ver">{version}</span>
          </div>
          <div className="about-sub">
            Kikoeru 音声库入库前整理工具 · {LICENSE} 许可
          </div>
        </div>
      </div>

      <p className="about-desc">
        把本地收集来的、被改过后缀或层层套娃的压缩包，自动解压、过滤、补 RJ，并按 DLsite
        元数据重命名，整理成可直接入库 Kikoeru 的目录。只处理本地文件，解压交给 7-Zip。
      </p>

      <div className="about-sec">
        <h4>运行信息</h4>
        {state === 'loading' && <p className="about-note">正在读取运行信息…</p>}
        {state === 'offline' && (
          <p className="about-note">演示模式：未连接引擎，运行信息不可用。</p>
        )}
        {state === 'error' && (
          <p className="about-note">运行信息读取失败，请稍后重试。</p>
        )}
        {about && (
          <>
            <InfoRow
              label="数据目录"
              value={dataDir}
              copied={copied === 'data'}
              onCopy={dataDir ? () => copy('data', dataDir) : undefined}
              onOpen={openDataDir}
            />
            <InfoRow
              label="配置文件"
              value={configPath}
              copied={copied === 'config'}
              onCopy={configPath ? () => copy('config', configPath) : undefined}
            />
            <InfoRow
              label="7-Zip"
              value={sevenZipPath}
              detail={sevenZip?.version ? `7-Zip ${sevenZip.version}` : undefined}
              copied={copied === '7z'}
              onCopy={sevenZipPath ? () => copy('7z', sevenZipPath) : undefined}
            />
            {!sevenZipPath && (
              <p className="about-note">未检测到 7-Zip；可在「解压」页指定 7z.exe。</p>
            )}
            <InfoRow
              label="运行环境"
              value={`Python ${about.python}`}
              detail={about.platform}
            />
          </>
        )}
      </div>

      <div className="about-sec">
        <h4>开源许可</h4>
        <p className="about-desc">
          本项目以 <b>{LICENSE}</b> 许可发布，仅供个人合法备份与媒体库整理使用，与
          DLsite、Kikoeru 官方无任何关联。
        </p>
        <a className="about-link" href={REPO_URL} target="_blank" rel="noreferrer noopener">
          github.com/Sakyoriii/prekikoeru ↗
        </a>
      </div>

      <div className="about-sec">
        <h4>致谢</h4>
        <ul className="about-thanks">
          <li>
            <b>DLsite Rename</b>：DLsite 作品命名与元数据整理思路参考
          </li>
          <li>
            <b>Kikoeru</b>：本地音声库接口参考
          </li>
          <li>
            <b>7-Zip、pywebview、React、Vite</b> 等优秀开源项目
          </li>
        </ul>
      </div>
    </>
  );
}
