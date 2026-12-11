import { useEffect, useId, useState } from 'react';

import { getReplayBodyHex } from '../api/client';
import { errorMessage, msg, renderMessage, useT, type Message } from '../i18n';
import { MAX_HEX_BODY_BYTES, normalizeBodyHex, toSendPayload } from './replayModel';

function formatHex(hex: string): string {
  const lines = hex.match(/.{1,32}/g) ?? [];
  return lines.map((line) => line.match(/../g)?.join(' ') ?? '').join('\n');
}

export function ReplayHexBodyEditor({ text, bodyHex, onChange }: {
  text: string;
  bodyHex?: string | null;
  onChange: (hex: string) => void;
}) {
  const t = useT();
  const descriptionId = useId();
  const hasHexBody = bodyHex != null;
  const [seed, setSeed] = useState<
    { text: string; hex: string; error?: never } | { text: string; error: Message; hex?: never } | null
  >(null);

  useEffect(() => {
    if (hasHexBody) return;
    const controller = new AbortController();
    const load = async () => {
      try {
        const { body, headers } = toSendPayload('', text);
        if (body.length > MAX_HEX_BODY_BYTES) {
          setSeed({ text, error: msg('parse.replayHexTooLarge') });
          return;
        }
        const { hex } = await getReplayBodyHex({ body, headers }, controller.signal);
        if (!controller.signal.aborted) setSeed({ text, hex: formatHex(hex) });
      } catch (err) {
        if (!controller.signal.aborted) setSeed({ text, error: errorMessage(err) });
      }
    };
    void load();
    return () => controller.abort();
  }, [hasHexBody, text]);

  const currentSeed = seed?.text === text ? seed : null;
  const value = bodyHex ?? currentSeed?.hex ?? '';
  let invalid: Message | null = null;
  let size = 0;
  try {
    size = normalizeBodyHex(value).length / 2;
  } catch (err) {
    invalid = errorMessage(err);
  }
  const loadError = hasHexBody ? undefined : currentSeed?.error;
  const loading = !hasHexBody && currentSeed == null;

  return (
    <div className="replay-hex-body">
      {!loadError && (
        <p className="request-editor-notice muted" id={descriptionId}>
          {loading ? t('common.loading') :
            invalid ? t('replay.hexBody') : t('replay.hexBodyHelp', { count: size })}
        </p>
      )}
      {loadError ? (
        <p className="banner error">{renderMessage(loadError, t)}</p>
      ) : (
        <textarea
          className="replay-editor mono"
          aria-label={t('replay.hexBody')}
          aria-describedby={descriptionId}
          aria-invalid={Boolean(invalid)}
          spellCheck={false}
          autoCapitalize="off"
          autoComplete="off"
          disabled={loading}
          value={value}
          onChange={(event) => onChange(event.target.value)}
        />
      )}
      {invalid && <p className="banner error" role="alert">{renderMessage(invalid, t)}</p>}
    </div>
  );
}
