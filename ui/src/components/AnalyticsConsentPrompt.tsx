/** One-time, privacy-first consent shown by eligible release builds. */

import { useEffect, useState } from 'react';

import { getAnalyticsStatus, setAnalyticsEnabled } from '../api/client';
import { analyticsPreferenceChanged } from '../analytics';
import { useT } from '../i18n';
import { Dialog } from './Dialog';

export function AnalyticsConsentPrompt() {
  const t = useT();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    void getAnalyticsStatus()
      .then((status) => {
        if (active) setOpen(status.available && !status.prompted);
      })
      .catch(() => undefined);
    return () => { active = false; };
  }, []);

  const answer = async (enabled: boolean) => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const status = await setAnalyticsEnabled(enabled);
      analyticsPreferenceChanged(status);
      setOpen(false);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setBusy(false);
    }
  };

  return <Dialog
    open={open}
    title={t('analytics.promptTitle')}
    onClose={() => { void answer(false); }}
    className="analytics-consent-dialog"
    footer={<>
      <span className="spacer" />
      <button type="button" autoFocus disabled={busy} onClick={() => void answer(false)}>
        {t('analytics.promptDecline')}
      </button>
      <button type="button" className="primary" disabled={busy} onClick={() => void answer(true)}>
        {t('analytics.promptAccept')}
      </button>
    </>}
  >
    <p>{t('analytics.promptBody')}</p>
    <p className="muted">{t('analytics.promptPrivacy')}</p>
    {error && <div className="banner error" role="alert">{error}</div>}
  </Dialog>;
}
