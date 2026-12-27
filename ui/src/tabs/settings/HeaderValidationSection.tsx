import { useEffect, useState } from 'react';

import { getHeaderValidation, setHeaderValidation } from '../../api/client';
import { useT } from '../../i18n';
import { useToast } from '../../components/Toast';
import { useSettingsToast } from '../../components/useSettingsToast';

export function HeaderValidationSection() {
  const t = useT();
  const saved = useSettingsToast('headerValidation.section');
  const { showToast } = useToast();
  const [enabled, setEnabled] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    getHeaderValidation()
      .then((state) => { setEnabled(state.enabled); setLoaded(true); })
      .catch((error: Error) => showToast({ message: error.message, tone: 'error' }));
  }, [showToast]);

  const update = async (next: boolean) => {
    setBusy(true);
    try {
      setEnabled((await setHeaderValidation(next)).enabled);
      saved();
    } catch (error) {
      showToast({ message: `${t('headerValidation.section')}: ${(error as Error).message}`, tone: 'error' });
    } finally {
      setBusy(false);
    }
  };

  return (
    <section>
      <h3>{t('headerValidation.section')}</h3>
      <p className="muted">{t('headerValidation.help')}</p>
      <div className="settings-row">
        <label>
          <input
            type="checkbox"
            checked={enabled}
            disabled={!loaded || busy}
            onChange={(event) => void update(event.target.checked)}
          />{' '}
          {t('headerValidation.toggle')}
        </label>
      </div>
    </section>
  );
}
