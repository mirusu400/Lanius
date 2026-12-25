import { useT } from '../i18n';
import type { CodeDisplay } from './bodyFormat';
import { ResponseDownloadButton, type ResponseDownload } from './ResponseDownloadButton';

export function LineNumbersToggle({ pressed, onChange, disabled }: {
  pressed: boolean;
  onChange: (show: boolean) => void;
  disabled?: boolean;
}) {
  const t = useT();
  return <button type="button" className="code-display-toggle" aria-label={t('body.showLineNumbers')}
    title={t('body.showLineNumbers')} aria-pressed={pressed} disabled={disabled}
    onClick={() => onChange(!pressed)}>
    <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M3 4.5 4.5 3v5M3 8h3M3 12.5a1.5 1.5 0 1 1 3 0c0 1.3-3 2.6-3 4.5h3M9 5.5h8M9 14h8" />
    </svg>
  </button>;
}

export function CodeDisplayControls({ value, onChange, disabled, pluginView, responseDownload }: {
  value: CodeDisplay;
  onChange: (display: CodeDisplay) => void;
  disabled?: boolean;
  pluginView: boolean;
  responseDownload?: ResponseDownload;
}) {
  const t = useT();
  const { showLineEndings, wrap, showLineNumbers } = value;
  return <div className="code-display-controls">
    <button type="button" className="code-display-toggle" aria-label={t('body.showLineEndings')}
      title={t('body.showLineEndings')} aria-pressed={showLineEndings} disabled={disabled}
      onClick={() => onChange({ ...value, showLineEndings: !showLineEndings })}>
      <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M11 16V4H8a4 4 0 0 0 0 8h3M15 4v12M9 4h8" />
      </svg>
    </button>
    {responseDownload && <ResponseDownloadButton response={responseDownload} />}
    <button type="button" className="code-display-toggle" aria-label={t('body.wrap')}
      title={t('body.wrap')} aria-pressed={wrap} disabled={disabled}
      onClick={() => onChange({ ...value, wrap: !wrap })}>
      <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M3 5h14M3 9h11a3 3 0 0 1 0 6h-4m2-2-2 2 2 2M3 13h3" />
      </svg>
    </button>
    <LineNumbersToggle pressed={showLineNumbers} disabled={disabled || pluginView}
      onChange={show => onChange({ ...value, showLineNumbers: show })} />
  </div>;
}
