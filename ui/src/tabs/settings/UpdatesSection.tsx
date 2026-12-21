/** Is there a newer build than this one?
 *
 * Nightlies are compared by commit and releases by version, which
 * the engine does; this screen shows the answer, the link, and the
 * switch that stops it asking at all.
 */

import { useEffect, useState } from 'react';

import { useT } from '../../i18n';
import {
  autoCheckEnabled,
  channelPreference,
  lastCheckedAt,
  runCheck,
  setAutoCheckEnabled,
  setChannelPreference,
  useUpdates,
} from '../../updates';
import {
  canInstallUpdates,
  desktopUpdateCheck,
  desktopUpdateInstall,
  desktopUpdateProgress,
  getLockdown,
  supportsTerminalUpdate,
  type UpdateChannel,
  type UpdateCheck,
  type UpdateOffer,
  type UpdateRelease,
} from '../../api/client';
import { copyTextToClipboard } from '../../clipboard';
import { ExternalLink } from '../../components/ExternalLink';
import { LOCKDOWN_CHANGED } from '../../lockdownEvents';
import { flushAutosaves } from '../autosave';
import { useSettingsToast } from '../../components/useSettingsToast';

/** How often the download is asked how far it has got. Often enough to
 *  look live, rarely enough to be free. */
const PROGRESS_INTERVAL_MS = 400;

const RELEASES = 'https://github.com/mirusu400/Lanius/releases';
const MANUAL_UPDATE_COMMAND = 'curl -fsSL https://lanius.app/update.sh | sh';

function lockdownError(error: unknown): 'blocked' | 'unavailable' | null {
  const message = String(error);
  if (message.includes('LOCKDOWN_MODE_BLOCKED')) return 'blocked';
  if (message.includes('LOCKDOWN_STATUS_UNAVAILABLE')) return 'unavailable';
  return null;
}

/** A published build, named the way its release page names it. */
function releaseLabel(release: UpdateRelease | null): string | null {
  if (!release) return null;
  return release.name || release.tag || release.commit_short;
}

function published(value: string | null): string | null {
  if (!value) return null;
  const when = new Date(value);
  return Number.isNaN(when.getTime()) ? value : when.toLocaleDateString();
}

export function UpdatesSection() {
  const t = useT();
  const saved = useSettingsToast('updates.section');
  const { result, error, busy } = useUpdates();
  const [channel, setChannel] = useState<UpdateChannel | 'auto'>(
    () => channelPreference() ?? 'auto',
  );
  const [auto, setAuto] = useState(autoCheckEnabled);
  const [checkedAt, setCheckedAt] = useState<number | null>(lastCheckedAt);
  // The desktop shell installs updates itself; a browser cannot, and a
  // build made without a signing key has no updater to do it with.
  const [installing, setInstalling] = useState(false);
  const [percent, setPercent] = useState<number | null>(null);
  const [installError, setInstallError] = useState<{
    checked: UpdateCheck;
    message: string;
    allowManual: boolean;
  } | null>(null);
  const desktop = canInstallUpdates();
  // What the shell's own updater found. The engine's answer and this one
  // are different questions: the engine compares commits and can always
  // link to a download, while only a signed build with an updater in it
  // can be installed from here. A button that cannot work is worse than
  // no button, so it appears only once the shell has confirmed it.
  const [offer, setOffer] = useState<{
    checked: UpdateCheck;
    update: UpdateOffer | null;
    lockdown: ReturnType<typeof lockdownError>;
  } | null>(null);
  const [terminalUpdateAllowed, setTerminalUpdateAllowed] = useState(false);

  // The startup check may land while this screen is open, and the
  // timestamp lives in storage rather than in the result.
  useEffect(() => {
    if (!busy) setCheckedAt(lastCheckedAt());
  }, [busy, result]);

  const available = result?.update_available && result.reason === 'behind';
  useEffect(() => {
    if (!desktop || !available || !result) return;
    let live = true;
    void desktopUpdateCheck(result.channel)
      .then((found) => {
        if (live) setOffer({ checked: result, update: found, lockdown: null });
      })
      .catch((err: unknown) => {
        if (live) setOffer({ checked: result, update: null, lockdown: lockdownError(err) });
      });
    return () => {
      live = false;
    };
  }, [desktop, available, result]);

  useEffect(() => {
    if (!desktop) return;
    let revision = 0;
    const refresh = () => {
      const request = ++revision;
      setTerminalUpdateAllowed(false);
      void supportsTerminalUpdate()
        .then(async (supported) => supported && (await getLockdown()).effective === false)
        .then((allowed) => { if (request === revision) setTerminalUpdateAllowed(allowed); })
        .catch(() => undefined);
    };
    refresh();
    window.addEventListener(LOCKDOWN_CHANGED, refresh);
    return () => {
      revision++;
      window.removeEventListener(LOCKDOWN_CHANGED, refresh);
    };
  }, [desktop]);

  const chooseChannel = (next: UpdateChannel | 'auto') => {
    setChannel(next);
    setOffer(null);
    saved({ persisted: setChannelPreference(next === 'auto' ? null : next) });
    // The answer depends on the channel, so the one on screen is now
    // about a question nobody asked.
    void runCheck({ refresh: false });
  };

  const toggleAuto = (enabled: boolean) => {
    setAuto(enabled);
    saved({ persisted: setAutoCheckEnabled(enabled) });
  };

  const install = async () => {
    if (!result) return;
    setInstalling(true);
    setInstallError(null);
    setPercent(null);
    // Polled rather than pushed: a few seconds of bar is not worth an
    // event channel that has to keep working across Tauri versions.
    const timer = window.setInterval(() => {
      void desktopUpdateProgress()
        .then(({ downloaded, total }) =>
          setPercent(total ? Math.min(100, Math.round((downloaded / total) * 100)) : null),
        )
        .catch(() => undefined);
    }, PROGRESS_INTERVAL_MS);
    try {
      await flushAutosaves();
      // On Windows the installer closes the app, so this never returns;
      // everywhere else the app restarts itself onto the new build.
      await desktopUpdateInstall(result.channel);
    } catch (err) {
      const lockdown = lockdownError(err);
      setInstallError({
        checked: result,
        message: lockdown === 'unavailable'
          ? t('updates.lockdownStatusUnavailable')
          : String(err instanceof Error ? err.message : err),
        allowManual: lockdown === null,
      });
      setInstalling(false);
    } finally {
      window.clearInterval(timer);
    }
  };

  const installLabel = () => {
    if (!installing) return t('updates.install');
    return percent === null
      ? t('updates.installing')
      : t('updates.installProgress', { percent: String(percent) });
  };

  const latest = result?.latest ?? null;
  const checkedOffer = offer?.checked === result ? offer : null;
  const matchingOffer = checkedOffer?.update;
  const matchingError = installError?.checked === result ? installError : null;
  const showTerminalUpdater = terminalUpdateAllowed && !installing && !checkedOffer?.lockdown
    && (matchingError?.allowManual ?? true);
  const verdict = () => {
    if (!result) return null;
    if (available) {
      return (
        <>
          <div className="banner">
            {t('updates.available', { name: releaseLabel(latest) ?? '' })}{' '}
            {matchingOffer && (
              <button type="button" disabled={installing} onClick={() => void install()}>
                {installLabel()}
              </button>
            )}{' '}
            <ExternalLink href={latest?.url ?? result.download_url}>
              {t('updates.download')}
            </ExternalLink>
          </div>
          {matchingOffer && <p className="muted">{t('updates.installHelp')}</p>}
          {checkedOffer?.lockdown === 'unavailable' && (
            <div className="banner error">{t('updates.lockdownStatusUnavailable')}</div>
          )}
          {matchingError && (
            <div className="banner error">
              {t('updates.installFailed', { message: matchingError.message })}
            </div>
          )}
        </>
      );
    }
    if (result.reason === 'different') {
      // A local or unpublished commit is not out of date, but it is not
      // the build anyone else is running either.
      return <p className="muted">{t('updates.different')}</p>;
    }
    if (result.reason === 'current') return <p className="muted">{t('updates.current')}</p>;
    return <p className="muted">{t('updates.unknown')}</p>;
  };

  return (
    <section>
      <h3>{t('updates.section')}</h3>

      <div className="settings-row">
        <label htmlFor="update-channel">{t('updates.channel')}</label>
        <select
          id="update-channel"
          value={channel}
          onChange={(event) =>
            chooseChannel(event.target.value as UpdateChannel | 'auto')
          }
        >
          <option value="auto">{t('updates.channelAuto')}</option>
          <option value="stable">{t('updates.channelStable')}</option>
          <option value="nightly">{t('updates.channelNightly')}</option>
        </select>
        <button type="button" disabled={busy} onClick={() => void runCheck({ refresh: true })}>
          {busy ? t('updates.checking') : t('updates.check')}
        </button>
      </div>

      {error && <div className="banner error">{t('updates.failed', { message: error })}</div>}
      {verdict()}

      <dl className="settings-grid mono">
        <dt>{t('updates.latestStable')}</dt>
        <dd>
          <ReleaseCell release={result?.releases?.stable ?? null} />
        </dd>
        <dt>{t('updates.latestNightly')}</dt>
        <dd>
          <ReleaseCell release={result?.releases?.nightly ?? null} />
        </dd>
      </dl>

      <div className="settings-row">
        <label>
          <input
            type="checkbox"
            checked={auto}
            onChange={(event) => toggleAuto(event.target.checked)}
          />{' '}
          {t('updates.auto')}
        </label>
      </div>

      <div className="settings-row">
        <span className="muted">
          {checkedAt
            ? t('updates.lastChecked', { when: new Date(checkedAt).toLocaleString() })
            : t('updates.never')}
        </span>
      </div>

      <section aria-labelledby="manual-updates-heading">
        <h4 id="manual-updates-heading">{t('updates.manualSection')}</h4>
        <p className="muted">{t('updates.manualDownloadHelp')}</p>
        <div className="settings-row">
          <ExternalLink href={`${RELEASES}/latest`}>{t('updates.channelStable')}</ExternalLink>
          <ExternalLink href={`${RELEASES}/tag/nightly`}>{t('updates.channelNightly')}</ExternalLink>
          <ExternalLink href={RELEASES}>{t('updates.allReleases')}</ExternalLink>
        </div>
        {showTerminalUpdater && (
          <>
            <p className="muted">{t('updates.manualHelp')}</p>
            <pre className="mono settings-code"><code>{MANUAL_UPDATE_COMMAND}</code></pre>
            <button type="button" onClick={() => copyTextToClipboard(MANUAL_UPDATE_COMMAND, t('menu.copied'))}>
              {t('updates.copyCommand')}
            </button>
          </>
        )}
      </section>
    </section>
  );
}

function ReleaseCell({ release }: { release: UpdateRelease | null }) {
  const t = useT();
  const label = releaseLabel(release);
  if (!release || !label) return <span className="muted">{t('updates.none')}</span>;
  const when = published(release.published_at);
  return (
    <>
      {release.url ? (
        <ExternalLink href={release.url}>
          {label}
        </ExternalLink>
      ) : (
        label
      )}
      {when && <span className="muted"> {t('updates.published', { date: when })}</span>}
    </>
  );
}
