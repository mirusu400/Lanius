import { useState } from 'react';
import { saveResponseBody, type ResponseDownloadStage } from '../api/client';
import { useT } from '../i18n';
import { useToast } from './Toast';

export interface ResponseDownload {
  flowId: string;
  stage?: ResponseDownloadStage;
  path?: string | null;
  headers?: [string, string][] | null;
  mime?: string | null;
}

const MIME_EXTENSIONS: Record<string, string> = {
  'application/gzip': 'gz',
  'application/x-gzip': 'gz',
  'application/x-7z-compressed': '7z',
  'application/x-rar-compressed': 'rar',
  'application/vnd.rar': 'rar',
  'application/octet-stream': 'bin',
  'application/vnd.openxmlformats-officedocument.wordprocessingml.document': 'docx',
  'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': 'xlsx',
  'application/vnd.openxmlformats-officedocument.presentationml.presentation': 'pptx',
  'audio/mpeg': 'mp3',
  'image/jpeg': 'jpg',
  'image/svg+xml': 'svg',
  'image/vnd.microsoft.icon': 'ico',
  'text/javascript': 'js',
  'application/javascript': 'js',
  'text/plain': 'txt',
  'video/quicktime': 'mov',
};

function decodeName(value: string): string {
  try { return decodeURIComponent(value); } catch { return value; }
}

function safeName(value: string): string {
  const leaf = value.split(/[/\\]/).at(-1) ?? '';
  const clean = [...leaf].map((character) =>
    character.charCodeAt(0) <= 31 || '<>:"|?*'.includes(character) ? '_' : character,
  ).join('').trim().replace(/[. ]+$/, '');
  const name = clean.startsWith('.') ? `_${clean}` : clean;
  return /^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)/i.test(name) ? `_${name}` : name;
}

function responseFilename({ headers, path, mime }: ResponseDownload): string {
  const header = (key: string) => headers?.find(([name]) => name.toLowerCase() === key)?.[1];
  const disposition = header('content-disposition') ?? '';
  const parameters = new Map<string, string>();
  for (const match of disposition.matchAll(/;\s*(filename\*?)\s*=\s*(?:"((?:\\.|[^"\\])*)"|([^;]*))/gi)) {
    parameters.set(match[1].toLowerCase(), (match[2] ?? match[3]).trim());
  }
  const extended = /^utf-8'[^']*'(.*)$/i.exec(parameters.get('filename*') ?? '');
  const attachment = safeName(extended ? decodeName(extended[1]) : '')
    || safeName((parameters.get('filename') ?? '').replace(/\\(["\\])/g, '$1'));
  if (attachment) return attachment;

  let pathname = path?.split(/[?#]/, 1)[0] ?? '';
  if (pathname.includes('://')) {
    try { pathname = new URL(pathname).pathname; } catch { pathname = ''; }
  }
  const name = safeName(decodeName(pathname.split('/').at(-1) ?? ''));
  if (/\.[a-z0-9]{1,16}$/i.test(name)) return name;

  const contentType = (header('content-type') ?? mime ?? '').split(';', 1)[0].trim().toLowerCase();
  const subtype = contentType.split('/')[1]?.replace(/^x-/, '').split('+').at(-1) ?? '';
  const extension = Object.hasOwn(MIME_EXTENSIONS, contentType)
    ? MIME_EXTENSIONS[contentType]
    : /^[a-z0-9]{1,12}$/.test(subtype) ? subtype : 'bin';
  return `${name || 'response'}.${extension}`;
}

export function ResponseDownloadButton({ response }: { response: ResponseDownload }) {
  const t = useT();
  const { showToast } = useToast();
  const [saving, setSaving] = useState(false);
  const label = t('body.downloadResponse');

  const save = async () => {
    setSaving(true);
    try {
      await saveResponseBody(response.flowId, response.stage ?? 'recorded', responseFilename(response), label);
    } catch (error) {
      showToast({ tone: 'error', message: t('body.downloadFailed', {
        message: error instanceof Error ? error.message : String(error),
      }) });
    } finally {
      setSaving(false);
    }
  };

  return <button type="button" className="code-display-toggle" aria-label={label}
    title={label} disabled={saving} aria-busy={saving} onClick={() => void save()}>
    <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.5"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M10 3v9m-3-3 3 3 3-3M4 12v4h12v-4" />
    </svg>
  </button>;
}
